"""ha_core smoke: config gating, entity_choices shaping, error coercion -
no network (get_states is monkeypatched)."""

from __future__ import annotations

import io
import json
import threading
import urllib.error

import pytest
from flask import Flask

_STATES = [
    {"entity_id": "sensor.lounge_temp", "state": "21.4", "attributes": {"friendly_name": "Lounge"}},
    {"entity_id": "climate.hallway", "state": "heat", "attributes": {"friendly_name": "Hallway"}},
    {"entity_id": "light.desk", "state": "on", "attributes": {}},
]


def _core(app: Flask):
    return app.config["PLUGIN_REGISTRY"].get("ha_core").server_module


def test_state_events_subscribe_and_apply_snapshot_changes_and_removal(app, monkeypatch):
    core = _core(app)
    stop = threading.Event()
    sent, received = [], []
    messages = iter(
        [
            {"type": "auth_required"},
            {"type": "auth_ok"},
            {"id": 1, "type": "result", "success": True},
            {
                "id": 2,
                "type": "result",
                "success": True,
                "result": [{"entity_id": "sensor.printer", "state": "idle"}],
            },
            {
                "id": 1,
                "type": "event",
                "event": {
                    "data": {
                        "entity_id": "sensor.printer",
                        "new_state": {"entity_id": "sensor.printer", "state": "running"},
                    }
                },
            },
            {
                "id": 1,
                "type": "event",
                "event": {"data": {"entity_id": "sensor.printer", "new_state": None}},
            },
        ]
    )

    class Socket:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def send(self, message):
            sent.append(json.loads(message))

        def recv(self, **kwargs):
            return json.dumps(next(messages))

    def changed(entity_id, state):
        received.append((entity_id, state))
        if state is None:
            stop.set()

    monkeypatch.setattr("websockets.sync.client.connect", lambda *a, **kw: Socket())
    monkeypatch.setattr(core, "is_configured", lambda: True)
    monkeypatch.setattr(core, "base_url", lambda: "http://ha")
    monkeypatch.setattr(core, "token", lambda: "test-token")
    core.watch_state_changes(stop, lambda states: received.extend(states), changed)
    assert sent[1:] == [
        {"id": 1, "type": "subscribe_events", "event_type": "state_changed"},
        {"id": 2, "type": "get_states"},
    ]
    assert received == [
        {"entity_id": "sensor.printer", "state": "idle"},
        ("sensor.printer", {"entity_id": "sensor.printer", "state": "running"}),
        ("sensor.printer", None),
    ]


def test_unconfigured_choices_guide_the_user(app: Flask) -> None:
    core = _core(app)
    with app.app_context():
        assert not core.is_configured()
        choices = core.entity_choices()
        assert len(choices) == 1
        assert choices[0]["value"] == ""
        # Points at where the setting actually lives: the Settings area is
        # labelled Widgets, so "Plugins" would send people somewhere that
        # isn't in the nav.
        assert "Settings → Widgets" in choices[0]["label"]


def test_entity_choices_lists_sorts_and_filters(app: Flask, monkeypatch) -> None:
    core = _core(app)
    with app.app_context():
        store = app.config["SETTINGS_STORE"]
        store.update_section("plugins", {"ha_core": {"base_url": "http://ha", "token_secret": "t"}})
        monkeypatch.setattr(core, "get_states", lambda: _STATES)

        assert core.is_configured()
        all_choices = core.entity_choices()
        values = [c["value"] for c in all_choices]
        assert values == ["climate.hallway", "light.desk", "sensor.lounge_temp"]
        # friendly_name folded into the label; bare id when no friendly_name.
        labels = {c["value"]: c["label"] for c in all_choices}
        assert labels["sensor.lounge_temp"] == "Lounge (sensor.lounge_temp)"
        assert labels["light.desk"] == "light.desk"

        climate_only = core.entity_choices(domains=("climate",))
        assert [c["value"] for c in climate_only] == ["climate.hallway"]


def test_entity_choices_survive_unreachable_ha(app: Flask, monkeypatch) -> None:
    core = _core(app)
    with app.app_context():
        app.config["SETTINGS_STORE"].update_section(
            "plugins", {"ha_core": {"base_url": "http://ha", "token_secret": "t"}}
        )

        def boom() -> list:
            raise urllib.error.URLError("down")

        monkeypatch.setattr(core, "get_states", boom)
        choices = core.entity_choices()
        assert len(choices) == 1
        assert "unreachable" in choices[0]["label"].lower()


def test_coerce_error_is_friendly(app: Flask) -> None:
    core = _core(app)
    err = urllib.error.HTTPError("http://ha/api", 401, "Unauthorized", {}, io.BytesIO(b""))  # type: ignore[arg-type]
    try:
        msg = core.coerce_error(err)
    finally:
        err.close()
    assert "401" in msg
    assert "token" in msg


class _FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def _configure(app: Flask) -> None:
    app.config["SETTINGS_STORE"].update_section(
        "plugins", {"ha_core": {"base_url": "http://ha", "token_secret": "t"}}
    )


def test_call_service_omits_return_response(app: Flask, monkeypatch) -> None:
    """A fire-and-forget service call (light.turn_on) must NOT ask for
    return_response, which HA 400s for services that don't support it
    (the touch ha_failed regression)."""
    core = _core(app)
    seen: dict[str, object] = {}

    def fake_urlopen(req, timeout=0, context=None):
        seen["url"] = req.full_url
        seen["method"] = req.get_method()
        seen["body"] = req.data
        return _FakeResp(b"[]")

    with app.app_context():
        _configure(app)
        monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
        core.call_service(
            "light", "turn_on", data={"entity_id": ["light.a"], "brightness_pct": 100}
        )

    assert seen["method"] == "POST"
    assert seen["url"] == "http://ha/api/services/light/turn_on"
    assert "return_response" not in str(seen["url"])
    assert b"brightness_pct" in seen["body"]


def test_call_service_with_response_keeps_return_response(app: Flask, monkeypatch) -> None:
    core = _core(app)
    seen: dict[str, object] = {}

    def fake_urlopen(req, timeout=0, context=None):
        seen["url"] = req.full_url
        return _FakeResp(b"{}")

    with app.app_context():
        _configure(app)
        monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
        core.call_service_with_response("todo", "get_items", data={"entity_id": "todo.x"})

    assert "return_response" in str(seen["url"])


def test_render_template_posts_to_template_endpoint(app: Flask, monkeypatch) -> None:
    """render_template POSTs the template to /api/template and returns the
    rendered text verbatim (used by the HA device picker)."""
    core = _core(app)
    seen: dict[str, object] = {}

    def fake_urlopen(req, timeout=0, context=None):
        seen["url"] = req.full_url
        seen["method"] = req.get_method()
        seen["body"] = req.data
        return _FakeResp(b'[{"device_id": "abc"}]')

    with app.app_context():
        _configure(app)
        monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
        out = core.render_template("{{ integration_entities('opendisplay') }}")

    assert out == '[{"device_id": "abc"}]'
    assert seen["method"] == "POST"
    assert seen["url"] == "http://ha/api/template"
    assert b"integration_entities" in seen["body"]


def test_upload_media_posts_multipart_to_the_media_upload_endpoint(app: Flask, monkeypatch) -> None:
    """upload_media sends the file as multipart form data, with the target
    folder as ``media_content_id``, and returns the id HA stored it under
    (how a Tesserae outside the add-on hands HA an OpenDisplay frame)."""
    core = _core(app)
    seen: dict[str, object] = {}

    def fake_urlopen(req, timeout=0, context=None):
        seen["url"] = req.full_url
        seen["method"] = req.get_method()
        seen["body"] = req.data
        seen["content_type"] = req.get_header("Content-type")
        seen["auth"] = req.get_header("Authorization")
        return _FakeResp(
            b'{"media_content_id": "media-source://media_source/local/tesserae/tag.png"}'
        )

    png = b"\x89PNG\r\n\x1a\nfake"
    with app.app_context():
        _configure(app)
        monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
        out = core.upload_media("media-source://media_source/local/tesserae", "tag.png", png)

    assert out == "media-source://media_source/local/tesserae/tag.png"
    assert seen["method"] == "POST"
    assert seen["url"] == "http://ha/api/media_source/local_source/upload"
    assert seen["auth"] == "Bearer t"
    content_type = str(seen["content_type"])
    assert content_type.startswith("multipart/form-data; boundary=")
    boundary = content_type.split("boundary=", 1)[1].encode()
    body = seen["body"]
    assert isinstance(body, bytes)
    assert body.startswith(b"--" + boundary + b"\r\n")
    assert body.endswith(b"\r\n--" + boundary + b"--\r\n")
    assert b'name="media_content_id"\r\n\r\nmedia-source://media_source/local/tesserae\r\n' in body
    assert b'name="file"; filename="tag.png"\r\nContent-Type: image/png\r\n\r\n' + png in body


def test_upload_media_falls_back_to_the_expected_id(app: Flask, monkeypatch) -> None:
    """An HA that answers without a body still yields a usable media id."""
    core = _core(app)
    with app.app_context():
        _configure(app)
        monkeypatch.setattr(
            "urllib.request.urlopen", lambda req, timeout=0, context=None: _FakeResp(b"")
        )
        out = core.upload_media("media-source://media_source/local/tesserae/", "tag.png", b"x")
    assert out == "media-source://media_source/local/tesserae/tag.png"


def test_error_detail_reads_the_reason_home_assistant_gave(app: Flask, monkeypatch) -> None:
    """A failed service call answers 500 with ``{"message": ...}``. The
    request helper keeps that before closing the response, so a caller can
    say why (an OpenDisplay tag out of Bluetooth range) instead of "500"."""
    core = _core(app)
    body = io.BytesIO(b'{"message": "Device AA:BB is not reachable"}')

    def fake_urlopen(req, timeout=0, context=None):
        raise urllib.error.HTTPError(req.full_url, 500, "Internal Server Error", {}, body)  # type: ignore[arg-type]

    with app.app_context():
        _configure(app)
        monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
        try:
            core.call_service("opendisplay", "upload_image", data={})
        except urllib.error.HTTPError as err:
            assert core.error_detail(err) == "Device AA:BB is not reachable"
        else:
            raise AssertionError("expected an HTTPError")
    assert body.closed
    assert core.error_detail(RuntimeError("no detail")) == ""


class _FakeSocket:
    """A Home Assistant WebSocket that scripts its replies."""

    def __init__(self, replies: list[dict]) -> None:
        self.replies = [json.dumps(r) for r in replies]
        self.sent: list[dict] = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def recv(self, timeout=None):
        return self.replies.pop(0)

    def send(self, text: str) -> None:
        self.sent.append(json.loads(text))


def _fake_connect(monkeypatch, socket: _FakeSocket) -> dict:
    seen: dict = {}

    def connect(url, **kwargs):
        seen["url"] = url
        return socket

    monkeypatch.setattr("websockets.sync.client.connect", connect)
    return seen


def test_remove_media_deletes_over_the_websocket_api(app: Flask, monkeypatch) -> None:
    """HA only deletes local media over its WebSocket API: authenticate,
    send the one command, read its result."""
    core = _core(app)
    socket = _FakeSocket(
        [
            {"type": "auth_required"},
            {"type": "auth_ok"},
            {"id": 7, "type": "event"},  # unrelated traffic is skipped
            {"id": 1, "type": "result", "success": True},
        ]
    )
    seen = _fake_connect(monkeypatch, socket)
    media = "media-source://media_source/local/tesserae/tag.png"
    with app.app_context():
        _configure(app)
        assert core.remove_media(media) is True
    assert seen["url"] == "ws://ha/api/websocket"
    assert socket.sent[0] == {"type": "auth", "access_token": "t"}
    assert socket.sent[1] == {
        "id": 1,
        "type": "media_source/local_source/remove",
        "media_content_id": media,
    }


def test_remove_media_treats_an_already_missing_file_as_removed(app: Flask, monkeypatch) -> None:
    core = _core(app)
    socket = _FakeSocket(
        [
            {"type": "auth_required"},
            {"type": "auth_ok"},
            {"id": 1, "type": "result", "success": False, "error": {"code": "not_found"}},
        ]
    )
    _fake_connect(monkeypatch, socket)
    with app.app_context():
        _configure(app)
        assert core.remove_media("media-source://media_source/local/tesserae/x.png") is True


def test_remove_media_raises_when_the_token_is_refused(app: Flask, monkeypatch) -> None:
    core = _core(app)
    socket = _FakeSocket([{"type": "auth_required"}, {"type": "auth_invalid"}])
    _fake_connect(monkeypatch, socket)
    with app.app_context():
        _configure(app)
        try:
            core.remove_media("media-source://media_source/local/tesserae/x.png")
        except RuntimeError as err:
            assert "refused" in str(err)
        else:
            raise AssertionError("expected a refusal")


class _TrackedBody(io.BytesIO):
    """Stands in for the socket-backed body of an HTTP error response."""


def _http_error(url: str, code: int, body: _TrackedBody) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, "Unauthorized", {}, body)  # type: ignore[arg-type]


def test_http_error_response_is_closed(app: Flask, monkeypatch) -> None:
    """A rejected request must close the error response it raises. Leaving it
    open held one socket in CLOSE_WAIT per poll until the process ran out of
    file descriptors (#444)."""
    core = _core(app)
    core._reset_auth_cooldown()
    bodies: list[_TrackedBody] = []

    def fake_urlopen(req, timeout=0, context=None):
        body = _TrackedBody(b"404: Not Found")
        bodies.append(body)
        raise _http_error(req.full_url, 404, body)

    with app.app_context():
        _configure(app)
        monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
        try:
            core.get_state("sensor.gone")
        except urllib.error.HTTPError as err:
            # Checked while the error is still referenced: dropping the last
            # reference closes the body too, which hid the leak whenever the
            # error got caught somewhere that kept it alive.
            assert bodies and all(b.closed for b in bodies)
            assert err.code == 404
            assert "not found" in core.coerce_error(err)
        else:
            raise AssertionError("expected HTTPError")


def test_rejected_token_backs_off_until_settings_change(app: Flask, monkeypatch) -> None:
    """After a 401, the same URL + token pair is not sent to HA again for a
    while (each try is an invalid-login entry in HA's log, #444). A new
    token gets through at once."""
    core = _core(app)
    core._reset_auth_cooldown()
    calls: list[str] = []

    def fake_urlopen(req, timeout=0, context=None):
        calls.append(req.headers.get("Authorization", ""))
        if req.headers.get("Authorization") == "Bearer t":
            raise _http_error(req.full_url, 401, _TrackedBody(b""))
        return _FakeResp(b"[]")

    try:
        with app.app_context():
            _configure(app)
            monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
            for _ in range(3):
                try:
                    core.request_json("/api/states")
                except urllib.error.HTTPError as err:
                    assert err.code == 401
                    assert "token" in core.coerce_error(err)
                else:
                    raise AssertionError("expected HTTPError")
            assert len(calls) == 1

            app.config["SETTINGS_STORE"].update_section(
                "plugins", {"ha_core": {"base_url": "http://ha", "token_secret": "fresh"}}
            )
            assert core.request_json("/api/states") == []
            assert len(calls) == 2
    finally:
        core._reset_auth_cooldown()


def test_admin_only_401_does_not_block_other_requests(app: Flask, monkeypatch) -> None:
    """#553: HA answers 401 to a good token on an admin-only endpoint when
    its user is not an administrator. That backs off the admin-only
    endpoints, not the states and services the token is allowed to read."""
    core = _core(app)
    core._reset_auth_cooldown()
    calls: list[str] = []

    def fake_urlopen(req, timeout=0, context=None):
        calls.append(req.full_url)
        if "/api/template" in req.full_url or "/api/diagnostics/" in req.full_url:
            raise _http_error(req.full_url, 401, _TrackedBody(b""))
        return _FakeResp(b"[]")

    try:
        with app.app_context():
            _configure(app)
            monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
            for _ in range(2):
                try:
                    core.render_template("{{ 1 }}")
                except urllib.error.HTTPError as err:
                    assert err.code == 401
                else:
                    raise AssertionError("expected HTTPError")
            # The second template request, and the other admin-only
            # endpoint, never left: HA logs each one as an invalid login.
            try:
                core.request_json("/api/diagnostics/config_entry/abc")
            except urllib.error.HTTPError as err:
                assert err.code == 401
            else:
                raise AssertionError("expected HTTPError")
            assert len(calls) == 1
            assert core.request_json("/api/states") == []
            assert len(calls) == 2
    finally:
        core._reset_auth_cooldown()


def test_refused_event_token_shares_rest_cooldown(app, monkeypatch):
    import threading

    import pytest

    core = _core(app)
    core._reset_auth_cooldown()
    now = [1000.0]
    connections = []
    monkeypatch.setattr(core.time, "monotonic", lambda: now[0])

    def connect(*args, **kwargs):
        connections.append(now[0])
        return _FakeSocket([{"type": "auth_required"}, {"type": "auth_invalid"}])

    monkeypatch.setattr("websockets.sync.client.connect", connect)
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda *a, **kw: pytest.fail("REST bypassed cooldown")
    )
    try:
        with app.app_context():
            _configure(app)
            for offset in (0, 30, 60, 299):
                now[0] = 1000.0 + offset
                with pytest.raises(urllib.error.HTTPError) as error:
                    core.watch_state_changes(
                        threading.Event(), lambda states: None, lambda *a: None
                    )
                assert error.value.code == 401
                with pytest.raises(urllib.error.HTTPError):
                    core.request_json("/api/states")
            assert connections == [1000.0]
            now[0] = 1300.0
            with pytest.raises(urllib.error.HTTPError):
                core.watch_state_changes(threading.Event(), lambda states: None, lambda *a: None)
            assert connections == [1000.0, 1300.0]
            app.config["SETTINGS_STORE"].update_section(
                "plugins", {"ha_core": {"base_url": "http://ha", "token_secret": "fresh"}}
            )
            with pytest.raises(urllib.error.HTTPError):
                core.watch_state_changes(threading.Event(), lambda states: None, lambda *a: None)
            assert len(connections) == 3
    finally:
        core._reset_auth_cooldown()


def test_event_subscription_respects_rest_auth_failure(app, monkeypatch):
    import threading

    import pytest

    core = _core(app)
    core._reset_auth_cooldown()
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, **kw: (_ for _ in ()).throw(_http_error(req.full_url, 401, _TrackedBody(b""))),
    )
    monkeypatch.setattr(
        "websockets.sync.client.connect", lambda *a, **kw: pytest.fail("cooldown bypassed")
    )
    try:
        with app.app_context():
            _configure(app)
            with pytest.raises(urllib.error.HTTPError):
                core.request_json("/api/states")
            with pytest.raises(urllib.error.HTTPError):
                core.watch_state_changes(threading.Event(), lambda states: None, lambda *a: None)
    finally:
        core._reset_auth_cooldown()


class _RetryStop:
    def __init__(self, limit=5):
        self.waits = []
        self.limit = limit

    def is_set(self):
        return len(self.waits) >= self.limit

    def wait(self, delay):
        self.waits.append(delay)
        return self.is_set()


def _conditioned_lineup(app):
    from app.state.conditions import Condition
    from app.state.deck_model import Deck, DeckPage

    deck = Deck(
        id="events",
        name="Events",
        advance="timer",
        advance_mode="priority",
        pages=[
            DeckPage(
                page_id="home",
                conditions=[
                    Condition(
                        source_kind="ha_entity",
                        source_id="sensor.activity",
                        operator="==",
                        value="on",
                    )
                ],
            )
        ],
    )
    app.config["DECK_STORE"].upsert(deck)
    return deck


def test_event_listener_backs_off_exponentially(app, monkeypatch):
    core = _core(app)
    _conditioned_lineup(app)
    with app.app_context():
        _configure(app)

    def failed(*args, **kwargs):
        raise OSError("unreachable")

    monkeypatch.setattr(core, "watch_state_changes", failed)
    stop = _RetryStop()
    app.config["SCHEDULER"]._ha_state_listener(stop)
    assert stop.waits == [30, 60, 120, 240, 300]


def test_event_listener_waits_until_a_lineup_needs_home_assistant(app, monkeypatch):
    import pytest

    core = _core(app)
    with app.app_context():
        _configure(app)
    monkeypatch.setattr(core, "watch_state_changes", lambda *a, **kw: pytest.fail("unused socket"))
    stop = _RetryStop(1)
    app.config["SCHEDULER"]._ha_state_listener(stop)
    assert stop.waits == [30]


def test_event_stream_closes_when_last_ha_lineup_is_disabled(app, monkeypatch):
    import threading

    core = _core(app)
    deck = _conditioned_lineup(app)
    scheduler = app.config["SCHEDULER"]
    socket = _FakeSocket(
        [
            {"type": "auth_required"},
            {"type": "auth_ok"},
            {"id": 1, "success": True},
            {"id": 2, "type": "result", "success": True, "result": _STATES},
        ]
    )
    _fake_connect(monkeypatch, socket)

    def snapshot(states):
        app.config["DECK_STORE"].upsert(deck.model_copy(update={"enabled": False}))

    # The loop asks whether it is still needed once a second, not once per
    # message: let a second pass on every reading of the clock.
    clock = iter(range(1000, 2000))
    monkeypatch.setattr(core.time, "monotonic", lambda: float(next(clock)))
    with app.app_context():
        _configure(app)
        assert scheduler.has_ha_lineup_conditions()
        core.watch_state_changes(
            threading.Event(),
            snapshot,
            lambda *a: None,
            is_needed=scheduler.has_ha_lineup_conditions,
        )
        assert not scheduler.has_ha_lineup_conditions()
        assert socket.replies == []


def test_event_stream_checks_lineups_and_settings_once_a_second_not_per_event(app, monkeypatch):
    """A busy Home Assistant sends tens of state events a second. ``is_needed``
    and the credentials check read lineups and settings from disk, so they run
    on a one-second clock, never once per event."""
    import threading

    core = _core(app)
    stop = threading.Event()
    events = [
        {
            "id": 1,
            "type": "event",
            "event": {"data": {"entity_id": f"sensor.s{i}", "new_state": {"state": str(i)}}},
        }
        for i in range(200)
    ]
    socket = _FakeSocket(
        [
            {"type": "auth_required"},
            {"type": "auth_ok"},
            {"id": 1, "success": True},
            {"id": 2, "type": "result", "success": True, "result": _STATES},
            *events,
        ]
    )
    _fake_connect(monkeypatch, socket)
    seen: list[str] = []
    asked: list[float] = []
    settings_reads: list[float] = []
    now = [1000.0]
    monkeypatch.setattr(core.time, "monotonic", lambda: now[0])

    def changed(entity_id, state):
        seen.append(entity_id)
        if len(seen) == 100:
            now[0] += 1.0  # a second passes halfway through the burst
        if len(seen) == len(events):
            stop.set()

    def needed():
        asked.append(now[0])
        return True

    with app.app_context():
        _configure(app)
        url, access_token = core.base_url(), core.token()

        def counted_url():
            settings_reads.append(now[0])
            return url

        monkeypatch.setattr(core, "base_url", counted_url)
        monkeypatch.setattr(core, "token", lambda: access_token)
        core.watch_state_changes(stop, lambda states: None, changed, is_needed=needed)
    assert len(seen) == 200
    assert asked == [1000.0, 1001.0]
    # A handful to open the session, then one per second of the stream:
    # nowhere near one per event.
    assert settings_reads.count(1001.0) == 1
    assert len(settings_reads) < 10


def test_failed_event_connection_does_not_mark_rest_states_stale(app, monkeypatch):
    """A connection that never comes up (a proxy that does not forward
    WebSockets) was reported as a dropped stream on every retry, which marked
    the states REST polling had just read as stale."""
    core = _core(app)
    _conditioned_lineup(app)
    with app.app_context():
        _configure(app)
    evaluator = app.config["CONDITION_EVALUATOR"]
    evaluator._ha_get_states = lambda: [{"entity_id": "sensor.activity", "state": "on"}]
    assert evaluator.refresh_ha_states()
    assert evaluator._ha_fresh

    def failed(*args, **kwargs):
        raise OSError("handshake refused")

    monkeypatch.setattr(core, "watch_state_changes", failed)
    app.config["SCHEDULER"]._ha_state_listener(_RetryStop(3))
    assert evaluator._ha_fresh


def test_dropped_event_stream_hands_back_to_rest(app, monkeypatch):
    core = _core(app)
    _conditioned_lineup(app)
    with app.app_context():
        _configure(app)
    evaluator = app.config["CONDITION_EVALUATOR"]

    def connected_then_dropped(stop, on_snapshot, on_change, *, is_needed=None):
        on_snapshot([{"entity_id": "sensor.activity", "state": "on"}])
        assert evaluator._ha_streaming and evaluator._ha_fresh
        raise OSError("connection lost")

    monkeypatch.setattr(core, "watch_state_changes", connected_then_dropped)
    app.config["SCHEDULER"]._ha_state_listener(_RetryStop(1))
    assert not evaluator._ha_streaming
    assert not evaluator._ha_fresh


def test_statistics_are_read_over_the_websocket_api(app: Flask, monkeypatch) -> None:
    """Long-term statistics (an hour's mean, lowest and highest) are only to
    be had over HA's WebSocket API; a start in milliseconds or as an ISO time
    reads as seconds, and an entity with none gives an empty list."""
    core = _core(app)
    core._history_cache.clear()
    socket = _FakeSocket(
        [
            {"type": "auth_required"},
            {"type": "auth_ok"},
            {
                "id": 1,
                "type": "result",
                "success": True,
                "result": {
                    "sensor.lounge_temp": [
                        {"start": 1_700_003_600_000, "mean": 21.5, "min": 21.0, "max": 22.0},
                        {"start": "2023-11-14T22:13:20+00:00", "mean": 20.0, "min": 19, "max": 21},
                        "nonsense",
                    ]
                },
            },
        ]
    )
    _fake_connect(monkeypatch, socket)
    with app.app_context():
        _configure(app)
        rows = core.statistics("sensor.lounge_temp", hours=72)
        # Asked again inside the cache's time, HA is not asked again.
        assert core.statistics("sensor.lounge_temp", hours=72) is rows
    sent = socket.sent[1]
    assert sent["type"] == "recorder/statistics_during_period"
    assert sent["statistic_ids"] == ["sensor.lounge_temp"]
    assert sent["period"] == "hour" and sent["types"] == ["mean", "min", "max"]
    assert rows == [
        {"start": 1_700_000_000.0, "mean": 20.0, "min": 19, "max": 21},
        {"start": 1_700_003_600.0, "mean": 21.5, "min": 21.0, "max": 22.0},
    ]


def test_statistics_refused_raise(app: Flask, monkeypatch) -> None:
    core = _core(app)
    core._history_cache.clear()
    socket = _FakeSocket(
        [
            {"type": "auth_required"},
            {"type": "auth_ok"},
            {"id": 1, "type": "result", "success": False, "error": {"message": "no recorder"}},
        ]
    )
    _fake_connect(monkeypatch, socket)
    with app.app_context():
        _configure(app)
        with pytest.raises(RuntimeError, match="no recorder"):
            core.statistics("binary_sensor.door", hours=100)
