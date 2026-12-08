"""Show-when rules on grid tiles: model, validation, evaluation, compose,
the JSON routes, bundles, duplicates and the re-render on change."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from flask import Flask
from flask.testing import FlaskClient

from app import bundle, tile_rules
from app.state.page_store import Cell, Page, PageStore, Panel
from app.state.tile_rules import (
    DaysRule,
    DeviceRule,
    EntityRule,
    ShowWhen,
    TileContent,
    TimeRule,
)
from app.tile_rules_routes import validate_show_when

TZ = ZoneInfo("Europe/Berlin")
# A Wednesday.
WED_0815 = datetime(2026, 12, 9, 8, 15, tzinfo=TZ)

STATES: dict[str, dict[str, Any]] = {
    "binary_sensor.front_door": {"entity_id": "binary_sensor.front_door", "state": "on"},
    "sensor.outside_temp": {
        "entity_id": "sensor.outside_temp",
        "state": "4.5",
        "attributes": {"unit_of_measurement": "C"},
    },
    "media_player.lounge": {
        "entity_id": "media_player.lounge",
        "state": "playing",
        "attributes": {"volume_level": 0.4, "source": "Radio", "is_volume_muted": False},
    },
    "sensor.broken": {"entity_id": "sensor.broken", "state": "unavailable"},
}


def ctx(
    now: datetime = WED_0815, device: str = "", *, readable: bool = True
) -> tile_rules.RuleContext:
    return tile_rules.RuleContext(
        now=now, device_id=device, ha_state=STATES.get, ha_readable=readable
    )


def door(op: str = "is", value: Any = "on", **kw: Any) -> EntityRule:
    return EntityRule(entity_id="binary_sensor.front_door", op=op, value=value, **kw)  # type: ignore[arg-type]


# -- the model ------------------------------------------------------------------


def _ruled_cell(**kw: Any) -> Cell:
    return Cell(
        id="c1",
        plugin="clock",
        x=0,
        y=0,
        w=400,
        h=240,
        show_when=ShowWhen(
            match="any",
            rules=[
                door(),
                TimeRule(start="22:00", end="06:00"),
                DaysRule(days=[5, 6]),
                DeviceRule(device_ids=["kitchen"]),
                EntityRule(
                    entity_id="media_player.lounge", attribute="volume_level", op="above", value=0.2
                ),
            ],
        ),
        otherwise=TileContent(plugin="weather_now", options={"units": "metric"}),
        **kw,
    )


def test_a_cell_round_trips_through_the_page_store(tmp_path: Path) -> None:
    path = tmp_path / "pages.json"
    store = PageStore(path)
    store.save(Page(id="p1", name="Hall", cells=[_ruled_cell()]))
    again = PageStore(path).get("p1")
    assert again is not None
    cell = again.cells[0]
    assert cell == _ruled_cell()
    raw = json.loads(path.read_text())["p1"]["cells"][0]
    assert raw["show_when"]["match"] == "any"
    assert raw["show_when"]["rules"][0] == {
        "kind": "entity",
        "entity_id": "binary_sensor.front_door",
        "op": "is",
        "value": "on",
    }
    assert raw["otherwise"]["plugin"] == "weather_now"


def test_an_old_cell_has_no_rules_and_stores_none(tmp_path: Path) -> None:
    path = tmp_path / "pages.json"
    store = PageStore(path)
    store.save(Page(id="p1", name="Hall", cells=[Cell(id="c", plugin="clock", x=0, y=0, w=1, h=1)]))
    raw = json.loads(path.read_text())["p1"]["cells"][0]
    assert "show_when" not in raw and "otherwise" not in raw
    cell = PageStore(path).get("p1").cells[0]  # type: ignore[union-attr]
    assert cell.show_when is None and cell.otherwise is None


def test_a_bad_stored_rule_is_dropped_not_fatal(tmp_path: Path, caplog: Any) -> None:
    path = tmp_path / "pages.json"
    cell = {
        "id": "c",
        "plugin": "clock",
        "x": 0,
        "y": 0,
        "w": 1,
        "h": 1,
        "show_when": {
            "match": "any",
            "rules": [
                {"kind": "moon", "phase": "full"},
                {"kind": "time", "start": "7am", "end": "9am"},
                {"kind": "days", "days": [0, 1]},
            ],
        },
        "otherwise": {"plugin": "clock", "zoom": 99},
    }
    path.write_text(json.dumps({"p1": {"id": "p1", "name": "x", "cells": [cell]}}))
    with caplog.at_level(logging.WARNING):
        loaded = PageStore(path).get("p1")
    assert loaded is not None
    sw = loaded.cells[0].show_when
    assert sw is not None and sw.match == "any"
    assert [r.kind for r in sw.rules] == ["days"]
    assert loaded.cells[0].otherwise is None
    assert "dropped a rule" in caplog.text


def test_a_stored_rule_set_with_nothing_readable_is_always_shown(tmp_path: Path) -> None:
    path = tmp_path / "pages.json"
    cell = {"id": "c", "x": 0, "y": 0, "w": 1, "h": 1, "show_when": "sometimes"}
    path.write_text(json.dumps({"p1": {"id": "p1", "name": "x", "cells": [cell]}}))
    assert PageStore(path).get("p1").cells[0].show_when is None  # type: ignore[union-attr]


# -- validation ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rule", "message"),
    [
        ({"kind": "entity", "entity_id": "Front Door", "op": "is", "value": "on"}, "domain.name"),
        ({"kind": "entity", "entity_id": "sensor.t", "op": "above", "value": "warm"}, "number"),
        ({"kind": "entity", "entity_id": "sensor.t", "op": "near", "value": "1"}, "Input should"),
        ({"kind": "time", "start": "7:00", "end": "09:00"}, "HH:MM"),
        ({"kind": "time", "start": "24:00", "end": "09:00"}, "HH:MM"),
        ({"kind": "time", "start": "09:00", "end": "09:00"}, "same time"),
        ({"kind": "days", "days": [7]}, "0 (Monday) to 6"),
        ({"kind": "days", "days": []}, "at least one day"),
        ({"kind": "device", "device_ids": ["nowhere"]}, "no display with id nowhere"),
        ({"kind": "moon"}, "unknown rule kind"),
    ],
)
def test_validation_names_the_problem(rule: dict[str, Any], message: str) -> None:
    parsed, errors = validate_show_when({"match": "all", "rules": [rule]}, {"kitchen"})
    assert parsed is None
    assert len(errors) == 1 and errors[0]["index"] == 0
    assert message in errors[0]["message"]


def test_validation_accepts_every_kind_and_cleans_values() -> None:
    parsed, errors = validate_show_when(
        {
            "match": "any",
            "rules": [
                {
                    "kind": "entity",
                    "entity_id": " sensor.outside_temp ",
                    "op": "below",
                    "value": "5",
                },
                {"kind": "entity", "entity_id": "light.desk", "attribute": "", "value": 1.0},
                {"kind": "time", "start": "07:00", "end": "09:00"},
                {"kind": "days", "days": [4, 0, 0]},
                {"kind": "device", "device_ids": ["kitchen", "kitchen"]},
            ],
        },
        {"kitchen"},
    )
    assert errors == []
    assert parsed is not None
    temp, desk, _time, days, device = parsed.rules
    assert isinstance(temp, EntityRule) and temp.entity_id == "sensor.outside_temp"
    assert temp.value == 5.0
    assert isinstance(desk, EntityRule) and desk.attribute is None and desk.value == "1"
    assert isinstance(days, DaysRule) and days.days == [0, 4]
    assert isinstance(device, DeviceRule) and device.device_ids == ["kitchen"]


def test_no_rules_is_always() -> None:
    assert validate_show_when({"match": "all", "rules": []}, set()) == (None, [])
    assert validate_show_when(None, set()) == (None, [])
    _, errors = validate_show_when({"match": "some"}, set())
    assert errors and "match" in errors[0]["message"]


# -- evaluation ------------------------------------------------------------------


def test_entity_state_is_and_is_not() -> None:
    assert tile_rules.rule_passes(door("is", "on"), ctx())
    assert tile_rules.rule_passes(door("is", "ON"), ctx())  # case doesn't matter
    assert not tile_rules.rule_passes(door("is", "off"), ctx())
    assert tile_rules.rule_passes(door("is_not", "off"), ctx())
    assert not tile_rules.rule_passes(door("is_not", "on"), ctx())


def test_entity_numbers_above_and_below() -> None:
    temp = "sensor.outside_temp"
    assert tile_rules.rule_passes(EntityRule(entity_id=temp, op="below", value=5), ctx())
    assert not tile_rules.rule_passes(EntityRule(entity_id=temp, op="above", value=5), ctx())
    assert tile_rules.rule_passes(EntityRule(entity_id=temp, op="above", value="4"), ctx())
    # A reading that isn't a number makes a numeric rule false.
    broken = EntityRule(entity_id="sensor.broken", op="below", value=100)
    assert not tile_rules.rule_passes(broken, ctx())
    assert tile_rules.rule_passes(
        EntityRule(entity_id="sensor.broken", op="is", value="unavailable"), ctx()
    )


def test_entity_attribute() -> None:
    mp = "media_player.lounge"
    assert tile_rules.rule_passes(
        EntityRule(entity_id=mp, attribute="source", op="is", value="radio"), ctx()
    )
    assert tile_rules.rule_passes(
        EntityRule(entity_id=mp, attribute="volume_level", op="above", value=0.3), ctx()
    )
    assert tile_rules.rule_passes(
        EntityRule(entity_id=mp, attribute="is_volume_muted", op="is", value="false"), ctx()
    )
    assert not tile_rules.rule_passes(
        EntityRule(entity_id=mp, attribute="nope", op="is_not", value="x"), ctx()
    )


def test_unknown_entity_or_unreachable_ha_is_false_and_logged_once(caplog: Any) -> None:
    tile_rules._logged.clear()
    ghost = EntityRule(entity_id="binary_sensor.ghost", op="is_not", value="on")
    with caplog.at_level(logging.WARNING):
        assert not tile_rules.rule_passes(ghost, ctx())
        assert not tile_rules.rule_passes(ghost, ctx())
    assert caplog.text.count("binary_sensor.ghost not found") == 1
    # HA can't be read: even a rule that would hold is false.
    assert not tile_rules.rule_passes(door(), ctx(readable=False))


def test_time_window_with_and_without_midnight() -> None:
    day = TimeRule(start="07:00", end="09:00")
    assert tile_rules.rule_passes(day, ctx(WED_0815))
    assert tile_rules.rule_passes(day, ctx(WED_0815.replace(hour=7, minute=0)))
    assert not tile_rules.rule_passes(day, ctx(WED_0815.replace(hour=9, minute=0)))  # end exclusive
    night = TimeRule(start="22:00", end="06:00")
    assert tile_rules.rule_passes(night, ctx(WED_0815.replace(hour=23, minute=30)))
    assert tile_rules.rule_passes(night, ctx(WED_0815.replace(hour=0, minute=10)))
    assert tile_rules.rule_passes(night, ctx(WED_0815.replace(hour=5, minute=59)))
    assert not tile_rules.rule_passes(night, ctx(WED_0815.replace(hour=6, minute=0)))
    assert not tile_rules.rule_passes(night, ctx(WED_0815.replace(hour=12)))


def test_days() -> None:
    weekdays = DaysRule(days=[0, 1, 2, 3, 4])
    assert tile_rules.rule_passes(weekdays, ctx(WED_0815))
    saturday = WED_0815.replace(day=12)
    assert not tile_rules.rule_passes(weekdays, ctx(saturday))
    assert tile_rules.rule_passes(DaysRule(days=[5, 6]), ctx(saturday))


def test_device() -> None:
    rule = DeviceRule(device_ids=["kitchen", "hall"])
    assert tile_rules.rule_passes(rule, ctx(device="hall"))
    assert not tile_rules.rule_passes(rule, ctx(device="study"))
    assert not tile_rules.rule_passes(rule, ctx(device=""))


def test_all_and_any() -> None:
    rules = [door("is", "on"), DaysRule(days=[5])]
    assert not tile_rules.show_when_passes(ShowWhen(match="all", rules=rules), ctx())
    assert tile_rules.show_when_passes(ShowWhen(match="any", rules=rules), ctx())
    assert tile_rules.show_when_passes(None, ctx())
    assert tile_rules.show_when_passes(ShowWhen(rules=[]), ctx())


def test_a_rule_that_raises_is_false_not_a_crash() -> None:
    def boom(_eid: str) -> dict[str, Any] | None:
        raise RuntimeError("cache gone")

    broken = tile_rules.RuleContext(now=WED_0815, ha_state=boom, ha_readable=True)
    assert not tile_rules.rule_passes(door(), broken)


# -- applying to a page's cells -------------------------------------------------


def _dicts(*cells: Cell) -> list[dict[str, Any]]:
    return [c.model_dump(mode="json", exclude_none=True) for c in cells]


def test_apply_shows_content_otherwise_or_blank() -> None:
    plain = Cell(id="plain", plugin="clock", x=0, y=0, w=1, h=1)
    shown = Cell(
        id="shown",
        plugin="clock",
        x=0,
        y=0,
        w=1,
        h=1,
        on_tap="refresh",
        show_when=ShowWhen(rules=[door("is", "on")]),
        otherwise=TileContent(plugin="weather_now"),
    )
    swapped = shown.model_copy(
        update={"id": "swapped", "show_when": ShowWhen(rules=[door("is", "off")])}
    )
    blank = swapped.model_copy(update={"id": "blank", "otherwise": None})
    out = {
        c["id"]: c for c in tile_rules.apply_to_cells(_dicts(plain, shown, swapped, blank), ctx())
    }

    assert out["plain"] == _dicts(plain)[0]  # untouched, not even a new key
    assert out["shown"]["plugin"] == "clock" and out["shown"]["rule_state"] == "shown"
    assert out["shown"]["on_tap"] == "refresh"
    assert out["swapped"]["plugin"] == "weather_now"
    assert out["swapped"]["rule_state"] == "otherwise"
    assert "on_tap" not in out["swapped"]  # the main widget's tap stays with it
    assert out["blank"]["plugin"] is None and out["blank"]["rule_hidden"] is True
    for c in out.values():
        assert "show_when" not in c and "otherwise" not in c


def test_apply_preview_modes_force_the_answer() -> None:
    cell = Cell(
        id="c",
        plugin="clock",
        x=0,
        y=0,
        w=1,
        h=1,
        show_when=ShowWhen(rules=[door("is", "off")]),
        otherwise=TileContent(plugin="weather_now"),
    )
    assert tile_rules.apply_to_cells(_dicts(cell), ctx(), mode="show")[0]["plugin"] == "clock"
    on = cell.model_copy(update={"show_when": ShowWhen(rules=[door("is", "on")])})
    forced = tile_rules.apply_to_cells(_dicts(on), ctx(), mode="otherwise")[0]
    assert forced["plugin"] == "weather_now"


# -- compose ---------------------------------------------------------------------


class _FakeEvaluator:
    def __init__(self, states: dict[str, dict[str, Any]], readable: bool = True) -> None:
        self.states = states
        self.readable = readable
        self.refreshed = 0

    def ha_state(self, entity_id: str) -> dict[str, Any] | None:
        return self.states.get(entity_id)

    def ha_readable(self) -> bool:
        return self.readable

    def refresh_if_stale(self, max_age_s: float = 30.0) -> None:
        self.refreshed += 1


def _compose_page(app: Flask, show_when: ShowWhen, otherwise: TileContent | None) -> None:
    app.config["PAGE_STORE"].save(
        Page(
            id="ruled",
            name="Ruled",
            panel=Panel(w=800, h=480),
            cells=[
                Cell(id="left", plugin="clock", x=0, y=0, w=400, h=480),
                Cell(
                    id="right",
                    plugin="clock",
                    x=400,
                    y=0,
                    w=400,
                    h=480,
                    show_when=show_when,
                    otherwise=otherwise,
                ),
            ],
        )
    )


def _right_cell_markup(client: FlaskClient, query: str = "") -> str:
    resp = client.get(f"/compose/ruled?w=800&h=480{query}")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    start = body.index('data-cell-id="right"')
    return body[body.rindex("<div", 0, start) : body.index('<div class="cell-content">', start)]


def test_compose_honours_rules(app: Flask, client: FlaskClient) -> None:
    evaluator = _FakeEvaluator({"binary_sensor.front_door": {"state": "on"}})
    app.config["CONDITION_EVALUATOR"] = evaluator
    _compose_page(app, ShowWhen(rules=[door("is", "on")]), TileContent(plugin="weather_now"))
    cell = _right_cell_markup(client)
    assert 'data-plugin="clock"' in cell and 'data-rule="shown"' in cell
    assert evaluator.refreshed == 1

    evaluator.states["binary_sensor.front_door"] = {"state": "off"}
    cell = _right_cell_markup(client)
    assert 'data-plugin="weather_now"' in cell and 'data-rule="otherwise"' in cell

    # The editor's preview can force either answer; a push never can.
    assert 'data-plugin="clock"' in _right_cell_markup(client, "&rules=show")
    assert 'data-plugin="weather_now"' in _right_cell_markup(client, "&rules=show&for_push=1")


def test_compose_blank_tile_has_no_placeholder(app: Flask, client: FlaskClient) -> None:
    app.config["CONDITION_EVALUATOR"] = _FakeEvaluator({}, readable=False)
    _compose_page(app, ShowWhen(rules=[door("is", "on")]), None)
    cell = _right_cell_markup(client)
    assert "cell--ruled-off" in cell and "cell--empty" not in cell
    body = client.get("/compose/ruled?w=800&h=480").get_data(as_text=True)
    assert "pick a widget" not in body


def test_compose_device_rule_reads_the_device_in_the_url(app: Flask, client: FlaskClient) -> None:
    _compose_page(app, ShowWhen(rules=[DeviceRule(device_ids=["kitchen"])]), None)
    assert 'data-plugin="clock"' in _right_cell_markup(client, "&device_id=kitchen")
    assert "cell--ruled-off" in _right_cell_markup(client, "&device_id=hall")


def test_compose_time_and_days_use_the_settings_timezone(
    app: Flask, client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:  # type: ignore[override]
            fixed = datetime(2026, 12, 9, 7, 30, tzinfo=ZoneInfo("UTC"))  # 08:30 in Berlin
            return fixed.astimezone(tz) if tz else fixed

    monkeypatch.setattr(tile_rules, "datetime", _Clock)
    app.config["RESOLVE_TIMEZONE"] = lambda: TZ
    _compose_page(
        app,
        ShowWhen(rules=[TimeRule(start="08:00", end="09:00"), DaysRule(days=[2])]),
        None,
    )
    assert 'data-plugin="clock"' in _right_cell_markup(client)
    app.config["RESOLVE_TIMEZONE"] = lambda: ZoneInfo("UTC")  # 07:30 there
    assert "cell--ruled-off" in _right_cell_markup(client)


def test_a_page_without_rules_composes_as_before(app: Flask, client: FlaskClient) -> None:
    app.config["PAGE_STORE"].save(
        Page(
            id="ruled",
            name="Plain",
            panel=Panel(w=800, h=480),
            cells=[Cell(id="right", plugin="clock", x=0, y=0, w=800, h=480)],
        )
    )
    cell = _right_cell_markup(client)
    assert "data-rule" not in cell and 'data-plugin="clock"' in cell


def test_device_rules_ask_for_a_render_per_display() -> None:
    from app.push import _page_needs_per_device_render

    plain = Page(id="p", name="p", cells=[Cell(id="c", plugin="clock", x=0, y=0, w=1, h=1)])
    ruled = Page(
        id="p",
        name="p",
        cells=[
            Cell(
                id="c",
                plugin="clock",
                x=0,
                y=0,
                w=1,
                h=1,
                show_when=ShowWhen(rules=[DeviceRule(device_ids=["kitchen"])]),
            )
        ],
    )
    registry = SimpleNamespace(get=lambda _pid: None)
    assert not _page_needs_per_device_render(plain, registry)
    assert _page_needs_per_device_render(ruled, registry)


# -- routes ------------------------------------------------------------------------


def _sign_in(client: FlaskClient) -> None:
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})


def _fake_devices(app: Flask) -> None:
    kitchen = SimpleNamespace(id="kitchen", name="Kitchen panel", kind_of="x")
    builtin = SimpleNamespace(id="builtin", name="Kind", kind_of=None)
    app.config["DEVICE_REGISTRY"] = SimpleNamespace(
        devices={"kitchen": kitchen, "builtin": builtin}
    )


def _routes_page(app: Flask) -> None:
    app.config["PAGE_STORE"].save(
        Page(
            id="ruled",
            name="Ruled",
            status_bar_enabled=True,
            status_bar_cell_id="bar",
            cells=[
                Cell(id="bar", plugin="tesserae_status", x=0, y=0, w=800, h=48),
                Cell(id="c1", plugin="clock", x=0, y=48, w=800, h=432),
            ],
        )
    )


def test_routes_get_and_set_rules(app: Flask) -> None:
    _routes_page(app)
    client = app.test_client()
    _sign_in(client)
    _fake_devices(app)
    got = client.get("/pages/ruled/cells/c1/rules").get_json()
    assert got["show_when"] is None and got["now"]["state"] == "always"

    body = {
        "show_when": {
            "match": "all",
            "rules": [
                {"kind": "time", "start": "00:00", "end": "23:59"},
                {"kind": "device", "device_ids": ["kitchen"]},
            ],
        },
        "otherwise": {"plugin": "clock_analog", "options": {"face": "swiss", "bogus": 1}},
    }
    resp = client.post(
        "/pages/ruled/cells/c1/rules", json=body, headers={"X-Requested-With": "fetch"}
    )
    assert resp.status_code == 200, resp.get_json()
    out = resp.get_json()
    assert out["ok"] is True
    assert out["show_when"]["rules"][1] == {"kind": "device", "device_ids": ["kitchen"]}
    assert out["otherwise"]["options"]["face"] == "swiss"
    assert "bogus" not in out["otherwise"]["options"]
    stored = app.config["PAGE_STORE"].get("ruled").cells[1]
    assert stored.show_when is not None and stored.otherwise.plugin == "clock_analog"

    # Leaving a key out keeps it; null clears it.
    client.post("/pages/ruled/cells/c1/rules", json={"otherwise": None})
    stored = app.config["PAGE_STORE"].get("ruled").cells[1]
    assert stored.show_when is not None and stored.otherwise is None
    client.post("/pages/ruled/cells/c1/rules", json={"show_when": {"rules": []}})
    assert app.config["PAGE_STORE"].get("ruled").cells[1].show_when is None


def test_routes_refuse_bad_rules_and_the_status_bar(app: Flask) -> None:
    _routes_page(app)
    client = app.test_client()
    _sign_in(client)
    _fake_devices(app)
    bad = client.post(
        "/pages/ruled/cells/c1/rules",
        json={
            "show_when": {
                "rules": [
                    {"kind": "device", "device_ids": ["builtin"]},
                    {"kind": "time", "start": "25:00", "end": "01:00"},
                ]
            }
        },
    )
    assert bad.status_code == 400
    errors = bad.get_json()["errors"]
    assert [e["index"] for e in errors] == [0, 1]
    assert (
        client.post(
            "/pages/ruled/cells/c1/rules", json={"otherwise": {"plugin": "no_such_widget"}}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/pages/ruled/cells/bar/rules",
            json={"show_when": {"rules": [{"kind": "days", "days": [1]}]}},
        ).status_code
        == 400
    )
    assert client.get("/pages/ruled/cells/nope/rules").status_code == 404
    assert app.config["PAGE_STORE"].get("ruled").cells[1].show_when is None


def test_routes_need_sign_in(app: Flask) -> None:
    from app import auth

    # The login gate is left off in testing apps; put it on as production does.
    auth.install_gate(app, app.config["SETTINGS_STORE"])
    _routes_page(app)
    client = app.test_client()
    _sign_in(client)
    assert client.get("/pages/ruled/cells/c1/rules").status_code == 200
    anon = app.test_client()
    assert anon.get("/pages/ruled/cells/c1/rules").status_code in (302, 401, 403)
    assert anon.post("/pages/ruled/cells/c1/rules", json={}).status_code in (302, 401, 403)


def test_choices_list_displays_and_widgets(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    _fake_devices(app)
    data = client.get("/pages/rules/choices.json").get_json()
    assert data["devices"] == [{"id": "kitchen", "name": "Kitchen panel"}]
    clock = next(w for w in data["widgets"] if w["id"] == "clock_analog")
    face = next(o for o in clock["options"] if o["name"] == "face")
    assert face["type"] == "select" and face["choices"]


# -- bundles, duplicates, swaps --------------------------------------------------------


def test_rules_survive_export_and_import(app: Flask) -> None:
    app.config["PAGE_STORE"].save(Page(id="aaaaaaaaaaaa", name="Hall", cells=[_ruled_cell()]))
    stores = {
        "page_store": app.config["PAGE_STORE"],
        "deck_store": app.config["DECK_STORE"],
        "registry": app.config["PLUGIN_REGISTRY"],
    }
    doc, notes = bundle.build_bundle(
        page_ids=["aaaaaaaaaaaa"],
        deck_ids=[],
        data_root=Path(app.config["DATA_ROOT"]),
        version="test",
        **stores,
    )
    doc = json.loads(json.dumps(doc))
    assert "weather_now" in doc["requires"]
    assert any("names a display" in n for n in notes)
    report = bundle.apply_bundle(
        bundle.read_bundle(json.dumps(doc).encode()),
        replace_pages=set(),
        replace_lineups=set(),
        data_root=Path(app.config["DATA_ROOT"]),
        **stores,
    )
    copy_id = report.page_ids["aaaaaaaaaaaa"]
    assert copy_id != "aaaaaaaaaaaa"
    copy = app.config["PAGE_STORE"].get(copy_id)
    assert copy.cells[0].show_when == _ruled_cell().show_when
    assert copy.cells[0].otherwise == _ruled_cell().otherwise


def test_duplicate_and_swap_keep_rules_with_the_widget(app: Flask) -> None:
    store = app.config["PAGE_STORE"]
    other = Cell(id="c2", plugin="clock", x=400, y=0, w=400, h=240)
    store.save(Page(id="aaaaaaaaaaaa", name="Hall", cells=[_ruled_cell(), other]))
    client = app.test_client()
    _sign_in(client)
    client.post("/pages/aaaaaaaaaaaa/duplicate")
    copy = next(p for p in store.list() if p.id != "aaaaaaaaaaaa")
    assert copy.cells[0].show_when == _ruled_cell().show_when
    assert copy.cells[0].id != "c1"

    client.post(
        "/pages/aaaaaaaaaaaa/cells/c1/swap",
        json={"target": "c2"},
        headers={"X-Requested-With": "fetch"},
    )
    page = store.get("aaaaaaaaaaaa")
    assert page.cells[0].show_when is None
    assert page.cells[1].show_when == _ruled_cell().show_when


def test_saving_the_cell_form_keeps_the_rules(app: Flask) -> None:
    store = app.config["PAGE_STORE"]
    store.save(Page(id="aaaaaaaaaaaa", name="Hall", cells=[_ruled_cell()]))
    client = app.test_client()
    _sign_in(client)
    client.post(
        "/pages/aaaaaaaaaaaa/cells/c1",
        data={"plugin": "clock", "theme": "dark"},
        headers={"X-Requested-With": "fetch"},
    )
    cell = store.get("aaaaaaaaaaaa").cells[0]
    assert cell.theme == "dark"
    assert cell.show_when == _ruled_cell().show_when


# -- re-render on change ------------------------------------------------------------


def test_refresher_refreshes_only_pages_whose_answer_changed(tmp_path: Path) -> None:
    store = PageStore(tmp_path / "pages.json")
    door_page = Page(
        id="door",
        name="Door",
        cells=[
            Cell(
                id="c",
                plugin="clock",
                x=0,
                y=0,
                w=1,
                h=1,
                show_when=ShowWhen(rules=[door("is", "on"), DeviceRule(device_ids=["k"])]),
            )
        ],
    )
    morning = Page(
        id="morning",
        name="Morning",
        cells=[
            Cell(
                id="c",
                plugin="clock",
                x=0,
                y=0,
                w=1,
                h=1,
                show_when=ShowWhen(rules=[TimeRule(start="07:00", end="09:00")]),
            )
        ],
    )
    plain = Page(id="plain", name="Plain", cells=[Cell(id="c", x=0, y=0, w=1, h=1)])
    for p in (door_page, morning, plain):
        store.save(p)

    states = {"binary_sensor.front_door": {"state": "off"}}
    clock = {"now": WED_0815.replace(hour=6, minute=59)}
    refreshed: list[set[str]] = []

    def context(_now: datetime | None) -> tile_rules.RuleContext:
        return tile_rules.RuleContext(now=clock["now"], ha_state=states.get, ha_readable=True)

    refresher = tile_rules.TileRuleRefresher(
        page_store=store,
        context=context,
        refresh_pages=lambda ids, _now, _paused: refreshed.append(set(ids)),
        debounce_s=0.05,
    )
    assert refresher.watched_entities() == frozenset({"binary_sensor.front_door"})
    assert refresher.has_ha_rules()
    assert refresher.check() == set()  # the first look only records
    assert refresher.check() == set()

    clock["now"] = WED_0815.replace(hour=7, minute=0)  # the window opens
    assert refresher.check() == {"morning"}

    states["binary_sensor.front_door"] = {"state": "on"}
    assert refresher.check() == {"door"}
    assert refreshed == [{"morning"}, {"door"}]

    # An event on an entity no rule watches does nothing; a watched one
    # schedules a check.
    refresher.on_ha_state("light.unrelated")
    assert refresher._timer is None
    states["binary_sensor.front_door"] = {"state": "off"}
    refresher.on_ha_state("binary_sensor.front_door")
    refresher.on_ha_state("binary_sensor.front_door")  # coalesced into one check
    timer = refresher._timer
    assert timer is not None
    timer.join(2)
    assert refreshed == [{"morning"}, {"door"}, {"door"}]
    refresher.stop()


def test_the_app_wires_the_refresher_into_the_scheduler(app: Flask) -> None:
    refresher = app.config["TILE_RULE_REFRESHER"]
    assert app.config["SCHEDULER"].tile_rules_pass == refresher.check
