"""ha_todo smoke: composer renders for all 4 variants with ha_core mocked
- no HA connection, no network."""

from __future__ import annotations

import pytest
from flask import Flask
from flask.testing import FlaskClient

# Sample HA service response shape: items live under
# ``service_response[<entity_id>].items``. Each item has a uid + summary
# + status + optional due (ISO date or datetime).
_ITEMS = [
    {"uid": "001", "summary": "Milk", "status": "needs_action", "due": None},
    {"uid": "002", "summary": "Eggs", "status": "needs_action", "due": "2026-06-10"},
    {"uid": "003", "summary": "Bread", "status": "completed", "due": None},
]

_STATE = {
    "entity_id": "todo.shopping_list",
    "state": "2",
    "attributes": {"friendly_name": "Shopping List"},
}

_SERVICE_RESPONSE = {
    "changed_states": [],
    "service_response": {"todo.shopping_list": {"items": _ITEMS}},
}


def _core(app: Flask):
    return app.config["PLUGIN_REGISTRY"].get("ha_core").server_module


def _patch_core(monkeypatch, core):
    """Pin ha_core to a happy-path config + canned HA responses."""
    monkeypatch.setattr(core, "is_configured", lambda: True)
    monkeypatch.setattr(core, "get_state", lambda _eid: _STATE)
    monkeypatch.setattr(
        core,
        "call_service_with_response",
        lambda _d, _s, *, data: _SERVICE_RESPONSE,
    )
    monkeypatch.setattr(core, "friendly_name", lambda st: st["attributes"]["friendly_name"])


@pytest.mark.parametrize("variant", ["r1", "g2", "s3", "d4"])
@pytest.mark.parametrize("size", ["sm", "md", "lg"])
def test_todo_renders_items_per_variant(client: FlaskClient, variant: str, size: str) -> None:
    """Use ``?sample=1`` to short-circuit the widget's fetch() and let
    the gallery's widget_samples fixture provide the data. That's the
    same path /_test/widgets uses, exercises the full render shell
    without needing to mock HA service-call responses.

    The cell payload JSON (data-data attribute) carries each item's
    summary, so a substring grep proves the data reached the cell."""
    resp = client.get(
        f"/_test/render?plugin=ha_todo&size={size}&variant={variant}&theme=default&sample=1"
    )
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'data-plugin="ha_todo"' in body
    # Two sample items that aren't substrings of anything else in the
    # page chrome; if the data didn't reach the cell these would be
    # absent.
    assert "Pay the electric bill" in body
    assert "Refill prescription" in body


def test_todo_error_when_not_configured(app: Flask, client: FlaskClient, monkeypatch) -> None:
    monkeypatch.setattr(_core(app), "is_configured", lambda: False)
    resp = client.get("/_test/render?plugin=ha_todo&size=md")
    assert resp.status_code == 200
    assert "not configured" in resp.get_data(as_text=True)


def test_todo_max_items_truncation(monkeypatch) -> None:
    """``max_items`` is enforced server-side. Direct unit test on the
    server module so we don't need the full Flask app."""
    from plugins.ha_todo import server as widget_server

    class _FakeCore:
        @staticmethod
        def is_configured():
            return True

        @staticmethod
        def get_state(_eid):
            return _STATE

        @staticmethod
        def call_service_with_response(_d, _s, *, data):
            return _SERVICE_RESPONSE

        @staticmethod
        def friendly_name(st):
            return st["attributes"]["friendly_name"]

        @staticmethod
        def coerce_error(err):
            return str(err)

    monkeypatch.setattr(widget_server, "_core", lambda: _FakeCore)
    result = widget_server.fetch(
        {
            "entity_id": "todo.shopping_list",
            "max_items": 1,
            "include_completed": False,
        },
        settings={},
        ctx={},
    )
    # 1 needs_action item kept, completed item dropped.
    assert len(result["items"]) == 1
    assert result["items"][0]["summary"] == "Milk"
    assert result["needs_action_count"] == 2


def test_todo_include_completed(monkeypatch) -> None:
    from plugins.ha_todo import server as widget_server

    class _FakeCore:
        @staticmethod
        def is_configured():
            return True

        @staticmethod
        def get_state(_eid):
            return _STATE

        @staticmethod
        def call_service_with_response(_d, _s, *, data):
            return _SERVICE_RESPONSE

        @staticmethod
        def friendly_name(st):
            return st["attributes"]["friendly_name"]

        @staticmethod
        def coerce_error(err):
            return str(err)

    monkeypatch.setattr(widget_server, "_core", lambda: _FakeCore)
    result = widget_server.fetch(
        {
            "entity_id": "todo.shopping_list",
            "max_items": 8,
            "include_completed": True,
        },
        settings={},
        ctx={},
    )
    # Both needs_action items + the completed one all land.
    assert len(result["items"]) == 3
    assert result["completed_count"] == 1


def _fetch_with(monkeypatch, items: list[dict], **options) -> dict:
    """fetch() against a canned list, with "now" in UTC."""
    from datetime import UTC

    from plugins.ha_todo import server as widget_server

    class _FakeCore:
        @staticmethod
        def is_configured():
            return True

        @staticmethod
        def get_state(_eid):
            return _STATE

        @staticmethod
        def call_service_with_response(_d, _s, *, data):
            return {"service_response": {"todo.shopping_list": {"items": items}}}

        @staticmethod
        def friendly_name(st):
            return st["attributes"]["friendly_name"]

        @staticmethod
        def coerce_error(err):
            return str(err)

    monkeypatch.setattr(widget_server, "_core", lambda: _FakeCore)
    monkeypatch.setattr(widget_server, "_timezone", lambda: UTC)
    return widget_server.fetch(
        {"entity_id": "todo.shopping_list", "max_items": 20, **options}, settings={}, ctx={}
    )


def _dated_items() -> list[dict]:
    from datetime import UTC, datetime, timedelta

    today = datetime.now(UTC).date()

    def due(offset: int) -> str:
        return (today + timedelta(days=offset)).isoformat()

    return [
        {"uid": "1", "summary": "Next month", "status": "needs_action", "due": due(30)},
        {"uid": "2", "summary": "No date", "status": "needs_action", "due": None},
        {"uid": "3", "summary": "Tomorrow", "status": "needs_action", "due": due(1)},
        {"uid": "4", "summary": "Late", "status": "needs_action", "due": due(-2)},
        {"uid": "5", "summary": "Today", "status": "needs_action", "due": due(0)},
        {"uid": "6", "summary": "Done", "status": "completed", "due": due(-5)},
    ]


def _names(result: dict) -> list[str]:
    return [it["summary"] for it in result["items"]]


def test_due_options_default_to_the_whole_list_in_its_own_order(monkeypatch) -> None:
    """A cell saved before the options existed shows what it showed."""
    result = _fetch_with(monkeypatch, _dated_items())
    assert _names(result) == ["Next month", "No date", "Tomorrow", "Late", "Today"]
    assert result["needs_action_count"] == 5 and result["hidden_count"] == 0
    assert result["show_due"] is True


def test_due_window_today_keeps_today_overdue_and_undated(monkeypatch) -> None:
    result = _fetch_with(monkeypatch, _dated_items(), due_window="today")
    assert _names(result) == ["No date", "Late", "Today"]
    assert result["needs_action_count"] == 3 and result["hidden_count"] == 2
    # The whole list is still counted: nothing was changed in Home Assistant.
    assert result["total_count"] == 6


def test_due_window_days_overdue_and_undated_switches_and_due_order(monkeypatch) -> None:
    result = _fetch_with(
        monkeypatch,
        _dated_items(),
        due_window="days",
        due_days=1,
        include_overdue=False,
        include_undated=False,
        sort="due",
        show_due=False,
    )
    assert _names(result) == ["Today", "Tomorrow"]
    assert result["show_due"] is False

    by_due = _fetch_with(monkeypatch, _dated_items(), sort="due")
    assert _names(by_due) == ["Late", "Today", "Tomorrow", "Next month", "No date"]


def test_the_filter_runs_before_the_limit(monkeypatch) -> None:
    """With room for one item, it is the one the options choose, not the
    first in the list."""
    result = _fetch_with(
        monkeypatch, _dated_items(), max_items=1, due_window="today", include_undated=False
    )
    assert _names(result) == ["Late"]
    sorted_first = _fetch_with(monkeypatch, _dated_items(), max_items=1, sort="due")
    assert _names(sorted_first) == ["Late"]


def test_a_due_time_is_read_in_the_servers_zone(monkeypatch) -> None:
    """HA gives a timed item an ISO datetime with its own offset. 23:30 at
    UTC-5 is the next day in UTC, where this test's server is."""
    from datetime import UTC, datetime

    today = datetime.now(UTC).date()
    items = [
        {
            "uid": "1",
            "summary": "Late evening abroad",
            "status": "needs_action",
            "due": f"{today.isoformat()}T23:30:00-05:00",
        },
        {"uid": "2", "summary": "Unreadable", "status": "needs_action", "due": "soon"},
    ]
    result = _fetch_with(monkeypatch, items, due_window="today")
    # Tomorrow here, so outside today's window; a due date that cannot be
    # read counts as none, and undated items are kept by default.
    assert _names(result) == ["Unreadable"]
