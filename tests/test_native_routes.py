"""Native devices: the scene, the value stream and actions (app/native_routes.py)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from flask import Flask
from flask.testing import FlaskClient

from app import native_routes
from app.main import REPO_ROOT, create_app

SCENE: dict[str, Any] = {
    "scene": 0,
    "pages": [{"id": "home", "root": {"type": "toggle", "bind": "lamp", "action": "lamp.toggle"}}],
    "data": {"lamp": False, "note": "hello"},
    "actions": {"lamp.toggle": {"set": "lamp"}},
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
    a.config["SETTINGS_STORE"].patch_section("experiments", {"native_screens": True})
    return a


def _register(app: Flask, client: FlaskClient) -> dict[str, str]:
    """An admin session on `client`, a registered device, and its auth header."""
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    code = app.config["PAIRING_STORE"].issue(note="test").code
    resp = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps(
            {"device_id": "sticky", "kind": "esp32_client", "panel_w": 800, "panel_h": 480}
        ),
    )
    assert resp.status_code == 201
    token = app.config["DEVICE_REGISTRY"].get("sticky").manifest["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _parse(chunk: str) -> tuple[str, Any]:
    name, _, rest = chunk.partition("\n")
    return name[7:], json.loads(rest.partition("data: ")[2].strip())


def test_scene_needs_the_device_token(app: Flask) -> None:
    client = app.test_client()
    auth = _register(app, client)
    assert client.get("/api/v1/device/sticky/native/scene").status_code == 401
    resp = client.get("/api/v1/device/sticky/native/scene", headers=auth)
    assert resp.status_code == 200
    assert resp.get_json() == native_routes.DEFAULT_SCENE


def test_editor_saves_a_scene_and_refuses_one_without_pages(app: Flask) -> None:
    client = app.test_client()
    auth = _register(app, client)
    bad = client.put("/devices/native/sticky/scene.json", json={"pages": []})
    assert bad.status_code == 400
    assert "no pages" in bad.get_json()["error"]
    ok = client.put("/devices/native/sticky/scene.json", json=SCENE)
    assert ok.status_code == 200
    assert ok.get_json()["ok"] is True and ok.get_json()["connected"] is False
    assert client.get("/api/v1/device/sticky/native/scene", headers=auth).get_json() == SCENE
    assert client.get("/devices/native/sticky").status_code == 200


def test_stream_says_held_values_then_what_changes(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    client.put("/devices/native/sticky/scene.json", json=SCENE)
    device = app.config["DEVICE_REGISTRY"].get("sticky")
    hub = app.config["NATIVE_HUB"]
    hub.set_local("sticky", "note", "first")

    stream = native_routes._events(app, device)
    assert next(stream) == ":ok\n\n"  # at once, so the response's headers go out
    assert _parse(next(stream)) == ("value", {"key": "note", "value": "first"})
    assert _parse(next(stream)) == ("ready", {})  # every value said: a waking device may sleep
    assert hub.connected("sticky")

    hub.set_local("sticky", "note", "second")
    assert _parse(next(stream)) == ("value", {"key": "note", "value": "second"})

    hub.publish("sticky", "scene", {})
    assert _parse(next(stream))[0] == "scene"
    # After a new scene every value is said again.
    assert _parse(next(stream)) == ("value", {"key": "note", "value": "second"})
    assert _parse(next(stream))[0] == "ready"
    stream.close()
    assert not hub.connected("sticky")


def test_a_new_stream_ends_the_one_before(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    device = app.config["DEVICE_REGISTRY"].get("sticky")
    hub = app.config["NATIVE_HUB"]
    hub.set_local("sticky", "a", 1)
    first = native_routes._events(app, device)
    assert [next(first), _parse(next(first))[0]] == [":ok\n\n", "value"]
    second = native_routes._events(app, device)
    next(second)
    assert [_parse(chunk)[0] for chunk in first] == [
        "ready"
    ]  # what it had left to say, then it ends
    assert hub.connected("sticky")
    second.close()


def test_action_sets_a_held_value_and_an_unknown_one_is_refused(app: Flask) -> None:
    client = app.test_client()
    auth = _register(app, client)
    client.put("/devices/native/sticky/scene.json", json=SCENE)
    ok = client.post(
        "/api/v1/device/sticky/native/action",
        headers=auth,
        json={"id": "lamp.toggle", "value": True},
    )
    assert ok.status_code == 200
    assert app.config["NATIVE_HUB"].local("sticky") == {"lamp": True}
    values = client.get("/devices/native/sticky/values.json").get_json()
    assert values["values"] == {"lamp": True}

    unknown = client.post(
        "/api/v1/device/sticky/native/action", headers=auth, json={"id": "nope", "value": None}
    )
    assert unknown.status_code == 422
    assert client.post("/api/v1/device/sticky/native/action", json={"id": "x"}).status_code == 401


def test_home_assistant_states_become_scene_values() -> None:
    f = native_routes._from_ha
    assert f({"state": "21.5"}, None) == 21.5
    assert f({"state": "46"}, None) == 46
    assert f({"state": "on"}, None) == "on"
    assert f({"state": "unavailable"}, None) is None
    assert f({"state": "on", "attributes": {"brightness": 128}}, "brightness") == 128
    assert f(None, None) is None


def test_entities_are_empty_without_home_assistant(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    got = client.get("/devices/native/sticky/entities.json").get_json()
    assert got == {"configured": False, "entities": []}


def test_off_by_default_and_each_device_is_turned_on_by_itself(app: Flask) -> None:
    client = app.test_client()
    auth = _register(app, client)

    def heartbeat_config() -> dict[str, Any]:
        resp = client.post("/api/v1/device/sticky/status", headers=auth, json={})
        assert resp.status_code == 200
        config = resp.get_json()["config"]
        assert isinstance(config, dict)
        return config

    # Never turned on: the heartbeat says nothing of it.
    assert "native" not in heartbeat_config()
    assert (
        client.post("/devices/native/sticky/enabled.json", json={"enabled": "yes"}).status_code
        == 400
    )
    assert (
        client.post("/devices/native/sticky/enabled.json", json={"enabled": True}).status_code
        == 200
    )
    on = heartbeat_config()
    assert on["native"] is True
    # Drawing a scene, it is told how long that scene lets it sleep.
    assert on["sleep_interval_s"] == native_routes.wake_every_s(native_routes.DEFAULT_SCENE)
    client.post("/devices/native/sticky/enabled.json", json={"enabled": False})
    off = heartbeat_config()
    assert off["native"] is False
    assert off.get("sleep_interval_s") != native_routes.WAKE_DEFAULT_S

    # The experiment off: the routes are gone, and a device that was on is told to stop.
    client.post("/devices/native/sticky/enabled.json", json={"enabled": True})
    app.config["SETTINGS_STORE"].patch_section("experiments", {"native_screens": False})
    assert client.get("/api/v1/device/sticky/native/scene", headers=auth).status_code == 404
    assert client.get("/devices/native/sticky").status_code == 404
    assert heartbeat_config()["native"] is False


def test_editor_hears_what_the_firmware_can_do(app: Flask) -> None:
    client = app.test_client()
    auth = _register(app, client)

    def firmware() -> Any:
        return client.get("/devices/native/sticky/values.json").get_json()["firmware"]

    assert firmware() is None  # no heartbeat yet
    client.post("/api/v1/device/sticky/status", headers=auth, json={})
    assert firmware() == {"native": False, "store": None}  # a build without the native screen
    client.post(
        "/api/v1/device/sticky/status", headers=auth, json={"native": 0, "native_store": False}
    )
    assert firmware() == {"native": True, "store": False}  # it can draw, but cannot keep its page


def test_pictures_come_out_in_the_glass_s_own_form() -> None:
    import io

    from PIL import Image

    from app import native_pictures

    shade = Image.linear_gradient("L").resize((40, 20)).convert("RGB")
    png = io.BytesIO()
    shade.save(png, "PNG")

    four = native_pictures.to_glass(png.getvalue(), 40, 20, 4, cover=False)
    assert len(four) == 40 * 20 and set(four) <= {0, 85, 170, 255} and len(set(four)) == 4
    two = native_pictures.to_glass(png.getvalue(), 40, 20, 2, cover=False)
    assert set(two) == {0, 255}
    # A panel of sixteen greys gets all of them, each a multiple of 17.
    sixteen = native_pictures.to_glass(png.getvalue(), 40, 20, 16, cover=False)
    assert len(sixteen) == 40 * 20 and set(sixteen) == {17 * i for i in range(16)}
    lit = native_pictures.to_glass(png.getvalue(), 16, 16, 0, cover=True)  # cropped to fill
    assert len(lit) == 16 * 16 * 2


def test_a_picture_needs_a_source_and_a_size(app: Flask) -> None:
    client = app.test_client()
    auth = _register(app, client)
    scene = {**SCENE, "sources": {"week": {"picture": {"page": "nope"}}}}
    client.put("/devices/native/sticky/scene.json", json=scene)
    assert client.get("/api/v1/device/sticky/native/image/week", headers=auth).status_code == 400
    missing = client.get("/api/v1/device/sticky/native/image/lamp?w=64&h=64", headers=auth)
    assert missing.status_code == 404
    # The word a device is sent for a rendered picture changes with the clock.
    values = client.get("/devices/native/sticky/values.json").get_json()["values"]
    assert str(values["week"]).startswith("t")
    listing = client.get("/devices/native/sticky/tesserae.json").get_json()
    assert isinstance(listing["pages"], list) and len(listing["widgets"]) > 0


def test_a_key_can_say_what_it_sets(app: Flask) -> None:
    client = app.test_client()
    auth = _register(app, client)
    scene = {**SCENE, "actions": {"blind.up": {"set": "blind", "to": "open"}}}
    client.put("/devices/native/sticky/scene.json", json=scene)
    ok = client.post(
        "/api/v1/device/sticky/native/action", headers=auth, json={"id": "blind.up", "value": None}
    )
    assert ok.status_code == 200
    assert app.config["NATIVE_HUB"].local("sticky") == {"blind": "open"}


def test_preview_reads_the_sources_it_is_given(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    # No Home Assistant here: a source cannot be read, and is left out.
    got = client.post(
        "/devices/native/sticky/preview.json", json={"sources": {"t": {"ha": "sensor.t"}}}
    )
    assert got.status_code == 200
    assert got.get_json()["values"] == {}
    bad = client.post("/devices/native/sticky/picture", json={"source": {"ha": "x"}, "w": 8})
    assert bad.status_code == 400


def test_an_agent_reads_and_writes_a_scene(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    app.config["SETTINGS_STORE"].patch_section("experiments", {"mcp": True})
    guide = client.get("/api/mcp/native/guide")
    assert guide.status_code == 200
    assert "PARTS" in guide.get_json()["guide"]
    saved = client.put("/api/mcp/native/sticky/scene", json={"scene": SCENE})
    assert saved.status_code == 200
    assert client.get("/api/mcp/native/sticky/scene").get_json()["scene"] == SCENE
    assert saved.get_json()["enabled"] is False  # saving alone leaves it on dashboards
    on = client.put("/api/mcp/native/sticky/scene", json={"scene": SCENE, "enabled": True})
    assert on.get_json()["enabled"] is True
    # An open editor sees the save: the mark it watches has moved.
    before = client.get("/devices/native/sticky/values.json").get_json()["scene_mark"]
    changed = {**SCENE, "data": {"lamp": True}}
    client.put("/api/mcp/native/sticky/scene", json={"scene": changed})
    assert client.get("/devices/native/sticky/values.json").get_json()["scene_mark"] != before
    assert client.put("/api/mcp/native/sticky/scene", json={"scene": {}}).status_code == 422
    assert client.get("/api/mcp/native/nobody/scene").status_code == 404


def test_the_daily_heartbeat_says_how_far_native_screens_are_taken_up(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    settings = app.config["SETTINGS_STORE"]
    device = app.config["DEVICE_REGISTRY"].get("sticky")
    assert native_routes.usage(settings, [device]) == {
        "native_on": True,
        "native": False,
        "native_custom": False,
    }
    grid = {"scene": 0, "pages": [{"id": "p", "root": {"type": "grid", "children": []}}]}
    client.put("/devices/native/sticky/scene.json", json=grid)
    client.post("/devices/native/sticky/enabled.json", json={"enabled": True})
    assert native_routes.usage(settings, [device])["native"] is True
    assert native_routes.usage(settings, [device])["native_custom"] is False
    drawn = {"scene": 0, "pages": [{"id": "p", "root": {"type": "box", "children": []}}]}
    client.put("/devices/native/sticky/scene.json", json=drawn)
    assert native_routes.usage(settings, [device])["native_custom"] is True
    settings.patch_section("experiments", {"native_screens": False})
    assert native_routes.usage(settings, [device]) == {
        "native_on": False,
        "native": False,
        "native_custom": False,
    }


def test_a_change_home_assistant_announces_reaches_only_the_devices_that_read_it() -> None:
    hub = native_routes.NativeHub()
    kitchen, hall = hub.subscribe("kitchen"), hub.subscribe("hall")
    hub.watch("kitchen", {"light.kitchen"})
    hub.watch("hall", {"light.hall"})
    assert hub.live_state("light.kitchen") == (False, None)  # no session yet: ask instead
    hub.live_snapshot([{"entity_id": "light.kitchen", "state": "off"}])
    assert kitchen.get_nowait() == ("poll", None) and hall.get_nowait() == ("poll", None)
    hub.live_change("light.kitchen", {"entity_id": "light.kitchen", "state": "on"})
    assert kitchen.get_nowait() == ("poll", None)
    assert hall.empty()
    assert hub.live_state("light.kitchen") == (True, {"entity_id": "light.kitchen", "state": "on"})
    hub.live_lost()
    assert hub.live_state("light.kitchen") == (False, None)


def test_a_scene_names_the_entities_it_reads() -> None:
    scene = {
        "sources": {
            "a": {"ha": "sensor.a", "attribute": "x"},
            "b": {"todo": "todo.b"},
            "c": {"picture": {"ha": "media_player.c"}},
            "d": {"picture": {"page": "abc"}},
        }
    }
    assert native_routes.scene_entities(scene) == {"sensor.a", "todo.b", "media_player.c"}


def test_history_is_evenly_spaced_and_holds_the_last_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime, timedelta

    from app import native_pictures

    now = datetime.now(UTC)
    rows = [
        {"state": "10", "last_changed": (now - timedelta(hours=30)).isoformat()},
        {"state": "unavailable", "last_changed": (now - timedelta(hours=20)).isoformat()},
        {"state": "20", "last_changed": (now - timedelta(hours=12)).isoformat()},
        {"state": "30.5", "last_changed": (now - timedelta(hours=1)).isoformat()},
    ]

    class Core:
        def history(self, entity_id: str, hours: int = 24) -> list[dict[str, str]]:
            return rows

    monkeypatch.setattr(native_pictures, "_ha", lambda app: Core())
    points = native_pictures.history_points(Flask(__name__), "sensor.t", hours=24, points=5)
    assert points == [10.0, 10.0, 20.0, 20.0, 30.5]
    assert native_routes.scene_entities({"sources": {"h": {"history": "sensor.t"}}}) == {"sensor.t"}


def test_a_palette_from_a_picture_reads_on_itself() -> None:
    import io

    from PIL import Image

    from app import native_pictures

    def cover(colours: list[tuple[tuple[int, int, int], tuple[int, int, int, int]]]) -> bytes:
        img = Image.new("RGB", (64, 64), colours[0][0])
        for colour, box in colours[1:]:
            img.paste(colour, box)
        out = io.BytesIO()
        img.save(out, "PNG")
        return out.getvalue()

    # A dark cover with a small orange detail: the detail is the accent.
    vivid = native_pictures.palette_of(
        cover([((40, 30, 60), (0, 0, 0, 0)), ((255, 120, 20), (4, 4, 14, 14))])
    )
    red, green, blue = (int(vivid["accent"][i : i + 2], 16) for i in (1, 3, 5))
    assert red > green > blue
    # Black and white: nothing is invented, the accent stays close to grey.
    plain = native_pictures.palette_of(
        cover([((250, 250, 245), (0, 0, 0, 0)), ((10, 10, 10), (0, 0, 32, 64))])
    )
    r, g, b = (int(plain["accent"][i : i + 2], 16) for i in (1, 3, 5))
    assert max(r, g, b) - min(r, g, b) < 40
    for made in (vivid, plain):
        assert set(made) >= {"page", "card", "accent", "on_accent", "text", "muted", "line"}
        assert (
            native_pictures._contrast(
                tuple(int(made["text"][i : i + 2], 16) for i in (1, 3, 5)),  # type: ignore[arg-type]
                tuple(int(made["card"][i : i + 2], 16) for i in (1, 3, 5)),  # type: ignore[arg-type]
            )
            > 7
        )


def test_the_preview_page_is_good_for_its_ticket_alone(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    hub = app.config["NATIVE_HUB"]
    ticket = hub.put_job(
        {"scene": SCENE, "values": {}, "w": 800, "h": 480, "kind": 1, "page": 0, "ready": False}
    )
    assert client.get(f"/compose/_native/{ticket}").status_code == 200
    job = client.get(f"/compose/_native/{ticket}/job.json").get_json()
    assert job["scene"] == SCENE and job["ready"] is False
    asked = client.get(
        f"/compose/_native/{ticket}/asks", query_string={"list": '[["bg","800","480"]]'}
    )
    assert asked.status_code == 204
    assert hub.job(ticket)["asks"] == [["bg", "800", "480"]]
    assert client.get(f"/compose/_native/{ticket}/picture/bg?w=800&h=480").status_code == 404
    hub.drop_job(ticket)
    assert client.get(f"/compose/_native/{ticket}").status_code == 404
    assert client.get("/compose/_native/nonsense/job.json").status_code == 404


def test_a_widget_s_data_is_read_by_path() -> None:
    from app import native_pictures

    data = {
        "current": {"temp": 18.4, "summary": "Cloudy"},
        "hourly": [{"t": "09", "temp": 17}, {"t": "12", "temp": 21}],
        "days": [{"name": "Tue", "high": 22}],
    }
    assert native_pictures.field_of(data, "current.temp") == 18.4
    assert native_pictures.field_of(data, "hourly[].temp") == [17, 21]
    assert native_pictures.field_of(data, "days[0].high") == 22
    assert native_pictures.field_of(data, "nothing.here") is None
    rows = native_pictures.widget_value(
        data, {"field": "hourly", "rows": {"text": "t", "detail": "temp"}}
    )
    assert rows == [{"text": "09", "detail": "17"}, {"text": "12", "detail": "21"}]
    assert native_pictures.widget_value(data, {"field": "current.summary"}) == "Cloudy"


def test_a_widget_feeds_a_scene_its_data(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    from app import native_pictures

    client = app.test_client()
    _register(app, client)
    calls = []

    def probe(app_: Flask, key: str, options: Any) -> tuple[Any, str, str | None]:
        calls.append(key)
        return {"current": {"temp": 18.4}}, "live", None

    monkeypatch.setattr(native_pictures, "widget_probe", probe)
    got = client.post(
        "/devices/native/sticky/preview.json",
        json={
            "sources": {
                "out": {"widget": "weather", "field": "current.temp"},
                "out2": {"widget": "weather", "field": "current.temp"},
            }
        },
    )
    assert got.get_json()["values"] == {"out": 18.4, "out2": 18.4}
    assert calls == ["weather"]  # one fetch feeds every key that reads the widget


def test_a_picture_can_be_named_by_an_address_in_a_widget_s_data(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import native_pictures

    native_pictures._probe_kept.clear()
    data = {"items": [{"thumb": "https://example.org/a.jpg"}, {"thumb": ""}]}
    monkeypatch.setattr(native_pictures, "widget_probe", lambda a, k, o: (data, "live", None))
    of = {"widget": "news", "field": "items[0].thumb"}
    assert native_pictures.picture_address(app, of) == "https://example.org/a.jpg"
    first = native_pictures.picture_word(app, {"picture": of})
    assert first and first.startswith("u")
    # No address there: no picture, and nothing is fetched.
    assert (
        native_pictures.picture_word(
            app, {"picture": {"widget": "news", "field": "items[1].thumb"}}
        )
        is None
    )
    # Another address is another picture.
    other = native_pictures.picture_word(app, {"picture": {"url": "https://example.org/b.jpg"}})
    assert other and other != first
    # A widget shown whole is still a render of it, on a timer.
    assert str(native_pictures.picture_word(app, {"picture": {"widget": "news"}})).startswith("t")


def test_a_public_api_feeds_values_from_one_fetch(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import native_pictures

    client = app.test_client()
    _register(app, client)
    asked: list[str] = []

    def answer(url: str) -> Any:
        asked.append(url)
        if url.endswith("/pulls"):
            return [{"n": 1}, {"n": 2}, {"n": 3}]
        return {"stargazers_count": 1343, "owner": {"login": "someone"}}

    monkeypatch.setattr(native_pictures, "json_from", answer)
    repo = "https://api.example.org/repos/a/b"
    got = client.post(
        "/devices/native/sticky/preview.json",
        json={
            "sources": {
                "stars": {"json": repo, "field": "stargazers_count"},
                "who": {"json": repo, "field": "owner.login"},
                "prs": {"json": repo + "/pulls", "count": True},
            }
        },
    ).get_json()["values"]
    assert got == {"stars": 1343, "who": "someone", "prs": 3}
    assert sorted(asked) == [repo, repo + "/pulls"]  # each address once, whatever the order


def test_an_api_with_nothing_yet_is_asked_again_soon_but_not_at_once(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import native_pictures

    client = app.test_client()
    _register(app, client)
    answers: list[Any] = [{}, [{"total": 4}, {"total": 9}]]
    asked = []

    def answer(url: str) -> Any:
        asked.append(url)
        return answers[min(len(asked), len(answers)) - 1]

    monkeypatch.setattr(native_pictures, "json_from", answer)
    body = {"sources": {"weeks": {"json": "https://api.example.org/stats", "field": "[].total"}}}

    def look() -> Any:
        return client.post("/devices/native/sticky/preview.json", json=body).get_json()["values"]

    assert look() == {} and look() == {}
    assert len(asked) == 1  # the second look did not ask again
    app.config["NATIVE_HUB"].forget("wait:")  # a minute on
    assert look() == {"weeks": [4, 9]}


def test_a_calendar_s_events_carry_what_a_page_about_one_shows(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import native_pictures

    class Core:
        def request_json(self, path: str) -> list[dict[str, Any]]:
            return [
                {
                    "summary": "Dentist",
                    "start": {"dateTime": "2026-12-03T11:15:00+00:00"},
                    "end": {"dateTime": "2026-12-03T12:00:00+00:00"},
                    "location": "12 Quay St",
                    "description": "Check-up",
                },
                {"summary": "Bins", "start": {"date": "2026-12-04"}, "end": {"date": "2026-12-05"}},
            ]

    monkeypatch.setattr(native_pictures, "_ha", lambda app: Core())
    timed, all_day = native_pictures.calendar_events(app, "calendar.home")
    assert timed["text"] == timed["title"] == "Dentist"
    assert (timed["start"], timed["end"], timed["day"]) == ("11:15", "12:00", "Thu 3 Dec")
    assert (timed["where"], timed["notes"], timed["all_day"]) == ("12 Quay St", "Check-up", False)
    assert (all_day["start"], all_day["end"], all_day["all_day"]) == ("All day", "", True)


def test_a_sleeping_screen_wakes_as_often_as_its_scene_needs(app: Flask) -> None:
    page = {"id": "a", "root": {"type": "grid", "children": [{"type": "value", "bind": "t"}]}}
    clock = {"id": "b", "root": {"type": "col", "children": [{"type": "clock"}]}}
    assert native_routes.wake_every_s({"pages": [page]}) == 900
    assert native_routes.wake_every_s({"pages": [page, clock]}) == 60
    assert native_routes.wake_every_s({"pages": [page, clock], "wake_every": 3600}) == 3600
    assert native_routes.wake_every_s({"pages": [page], "wake_every": 5}) == 30
    assert native_routes.wake_every_s({"pages": [page], "look": "os7"}) == 60
    assert native_routes.wake_every_s({"pages": [page], "look": "os7", "wake_every": 900}) == 900
    assert native_routes.wake_every_s({"pages": [page], "wake_every": True}) == 900
