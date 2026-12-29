"""The only durable operation in Sketch should be creating an unbound dashboard."""

from itertools import combinations
from unittest.mock import Mock

import pytest

from app import sketch
from app.main import REPO_ROOT, create_app
from app.state.page_store import Page

PREVIEW = "/pages/sketch/preview"
CREATE = "/pages/sketch/create"


@pytest.fixture
def app(tmp_path):
    a = create_app(testing=True, data_root=tmp_path, plugins_dir=REPO_ROOT / "plugins")
    a.config["PAGE_STORE"].save(Page(id="old", name="Keep me"))
    return a


@pytest.fixture
def ha(app, monkeypatch):
    core = app.config["PLUGIN_REGISTRY"].get("ha_core").server_module
    monkeypatch.setattr(core, "is_configured", lambda: True)
    monkeypatch.setattr(
        core,
        "get_states",
        lambda: [
            {
                "entity_id": "ai_task.test",
                "attributes": {"supported_features": 1, "friendly_name": "Test task"},
            },
            {"entity_id": "ai_task.image", "attributes": {"supported_features": 2}},
            {
                "entity_id": "sensor.oven",
                "state": "201",
                "attributes": {"friendly_name": "Oven temperature"},
            },
        ],
    )
    call = Mock(
        return_value={
            "service_response": {
                "data": {
                    "widgets": "ha_entities, clock_word",
                    "theme": "dark",
                    "style": "mono",
                    "layout": "grid",
                }
            }
        }
    )
    monkeypatch.setattr(core, "call_service_with_response", call)
    return call


@pytest.mark.parametrize("size", [(801, 479), (479, 801), (400, 400), (101, 100)])
@pytest.mark.parametrize("count", range(1, 7))
@pytest.mark.parametrize("focus", [False, True])
def test_tiling(size, count, focus):
    w, h = size
    cells = sketch.boxes(w, h, count, focus)
    assert len(cells) == count
    assert sum(a * b for _, _, a, b in cells) == w * h
    for x, y, a, b in cells:
        assert 0 <= x < x + a <= w and 0 <= y < y + b <= h
    for (x, y, a, b), (p, q, c, d) in combinations(cells, 2):
        assert x + a <= p or p + c <= x or y + b <= q or q + d <= y


def test_local_revision_and_save(app):
    c = app.test_client()
    store = app.config["PAGE_STORE"]
    draft = c.post(PREVIEW, json={"prompt": "word clock, weather forecast and agenda"}).json[
        "draft"
    ]
    assert draft["widgets"] == ["clock_word", "weather_forecast", "calendar_day"]
    r = c.post(
        PREVIEW,
        json={
            "draft": draft,
            "prompt": "remove agenda and add sunrise then make sunrise larger, dark mono",
        },
    )
    assert r.status_code == 200 and r.cache_control.no_store
    assert 'data-plugin="clock_sunrise_sunset"' in r.json["html"]
    draft = r.json["draft"]
    assert draft["widgets"] == ["clock_sunrise_sunset", "clock_word", "weather_forecast"]
    assert len(store.list()) == 1
    r = c.post(CREATE, json={"name": "Morning", "draft": draft, "width": 480, "height": 800})
    assert r.status_code == 200
    p = store.get(r.json["url"].split("/")[-1])
    assert p.name == "Morning" and p.theme == "dark" and p.style == "mono"
    assert p.test_display_w == 480 and p.test_display_h == 800
    assert p.device_ids == [] and p.refresh_minutes == 0 and len(p.cells) == 3
    assert store.get("old").name == "Keep me"


def test_ai_private_context_and_no_replay(app, ha):
    c = app.test_client()
    assert list(c.get("/pages/sketch/home").json["tasks"]) == ["ai_task.test"]
    req = {"prompt": "a bedtime dashboard", "task": "ai_task.test", "entities": ["sensor.oven"]}
    result = c.post(PREVIEW, json=req)
    assert result.status_code == 200
    assert ha.call_args.args == ("ai_task", "generate_data")
    assert "sensor.oven" not in str(ha.call_args)
    assert "Oven temperature" not in str(ha.call_args)
    assert ha.call_args.kwargs["data"]["entity_id"] == "ai_task.test"
    r = c.post(CREATE, json={**req, "draft": result.json["draft"]})
    ha.assert_called_once()
    page = app.config["PAGE_STORE"].get(r.json["url"].split("/")[-1])
    assert page.cells[0].options == {"entities": ["sensor.oven"]}


def test_ai_unavailable_and_bad_output(app, ha):
    c = app.test_client()
    req = {"prompt": "a clock", "task": "ai_task.image"}
    assert c.post(PREVIEW, json=req).status_code == 422
    ha.assert_not_called()
    req["task"] = "ai_task.test"
    ha.return_value["service_response"]["data"]["widgets"] = "webpage"
    assert c.post(PREVIEW, json=req).status_code == 422
    ha.side_effect = TimeoutError("private upstream error")
    r = c.post(PREVIEW, json=req)
    assert r.status_code == 422 and b"private upstream error" not in r.data
    assert len(app.config["PAGE_STORE"].list()) == 1


def test_reject_invalid_edits(app):
    c = app.test_client()
    for payload in [
        {"prompt": "weather"},
        {"draft": {"widgets": []}},
        {"draft": {"widgets": ["clock_word"]}, "width": 4001},
        {"draft": {"widgets": ["clock_word"], "options": {"url": "anything"}}},
        {"draft": {"widgets": ["clock_word", "clock_word"]}},
        {"draft": {"widgets": ["ha_entities"]}, "entities": ["light.unknown"]},
        {"draft": {"widgets": ["clock_word"], "theme": "unknown"}},
        {"draft": {"widgets": ["webpage"]}},
        {"draft": {"widgets": ["clock_word"]}, "device_ids": ["hall"]},
    ]:
        assert c.post(CREATE, json=payload).status_code in (400, 422)
    assert len(app.config["PAGE_STORE"].list()) == 1
    app.config["PLUGIN_REGISTRY"].set_disabled("clock_word", True)
    assert c.post(CREATE, json={"draft": {"widgets": ["clock_word"]}}).status_code == 422
