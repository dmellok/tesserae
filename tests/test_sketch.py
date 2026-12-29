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


CHAT = "/agent/ada/chat"
OPTIONS = "/agent/ada/options"


def test_companions_share_a_validated_draft_but_have_distinct_voices(app, ha):
    c = app.test_client()
    c.post("/agent/ada/toggle", data={"enabled": "1"})
    assert "I’m Tess" in c.post(CHAT, json={"prompt": "Hi Tess"}).json["message"]
    mcp = c.post(CHAT, json={"prompt": "Can I use MCP?"})
    assert "external app" in mcp.json["message"] and mcp.json["spec"] is None
    one = c.post(CHAT, json={"prompt": "Clock and weather", "cat": "ada"})
    assert one.cache_control.no_store and "preview" in one.json["message"]
    assert one.json["spec"]["draft"]["widgets"] == ["clock_analog", "weather_now"]
    two = c.post(
        CHAT, json={"cat": "tux", "draft": one.json["spec"]["draft"], "prompt": "add news"}
    )
    assert "Draft ready" in two.json["message"]
    assert two.json["spec"]["draft"]["widgets"] == ["clock_analog", "weather_now", "news_rss"]
    assert c.post(CHAT, json={"prompt": "pair a display"}).json["spec"] is None
    assert len(app.config["PAGE_STORE"].list()) == 1
    ha.assert_not_called()


def test_chat_only_sends_layout_and_conversation_to_selected_task(app, ha):
    c = app.test_client()
    c.post("/agent/ada/toggle", data={"enabled": "1"})
    tasks = c.get("/agent/ada/tasks")
    assert list(tasks.json["tasks"]) == ["ai_task.test"] and b"oven" not in tasks.data
    args = {
        "prompt": "Make it dark",
        "provider": "ai_task.test",
        "cat": "tux",
        "history": [{"role": "user", "text": "I like clocks"}],
    }
    result = ha.return_value["service_response"]["data"]
    result["message"] = "Done."
    reply = c.post(CHAT, json=args)
    assert reply.json["spec"]["draft"]["theme"] == "dark"
    instructions = ha.call_args.kwargs["data"]["instructions"]
    assert "You are Tux" in instructions and "I like clocks" in instructions
    assert "oven" not in instructions and "Keep me" not in instructions
    result["widgets"] = "webpage"
    assert c.post(CHAT, json=args).status_code == 422
    assert c.post(CHAT, json={**args, "provider": "ai_task.image"}).status_code == 422
    for body in (
        {"cat": "invalid"},
        {"device_ids": ["a"]},
        {"prompt": "x" * 601},
        {"history": [{"role": "system", "text": "bad"}]},
    ):
        assert c.post(CHAT, json={**args, **body}).status_code == 400
    assert ha.call_count == 2
    assert len(app.config["PAGE_STORE"].list()) == 1


def test_chat_key_stays_server_side_and_no_provider_replay(app, monkeypatch):
    import json
    from unittest.mock import MagicMock

    from app import ada

    c = app.test_client()
    c.post("/agent/ada/toggle", data={"enabled": "1"})
    monkeypatch.setattr(ada.openai_images, "resolve_key", lambda: "")
    monkeypatch.setattr(ada.openai_images, "check_key", lambda key: (key == "synthetic-secret", ""))
    assert c.post(OPTIONS, json={"key": "invalid"}).status_code == 422
    saved = c.post(OPTIONS, json={"key": "synthetic-secret"})
    assert saved.json["saved"] and saved.cache_control.no_store
    assert b"synthetic-secret" not in saved.data + c.get("/onboarding/agent").data
    output = {
        "message": "Here you go.",
        "layout": "grid",
        "widgets": "clock_word",
        "theme": "light",
        "style": "bento",
    }
    response = MagicMock()
    response.__enter__.return_value.read.return_value = json.dumps(
        {
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": json.dumps(output)}],
                }
            ]
        }
    ).encode()
    call = Mock(return_value=response)
    monkeypatch.setattr(ada.urllib.request, "urlopen", call)
    args = {"prompt": "Design a clock", "cat": "ada", "provider": "openai"}
    reply = c.post(CHAT, json=args)
    spec = reply.json["spec"]
    req = call.call_args.args[0]
    assert req.full_url == "https://api.openai.com/v1/responses"
    assert req.headers["Authorization"] == "Bearer synthetic-secret"
    assert b"synthetic-secret" not in req.data and b"synthetic-secret" not in reply.data
    payload = json.loads(req.data)
    assert payload["store"] is False and "You are Ada" in payload["instructions"]
    assert c.post(PREVIEW, json=spec).status_code == 200
    assert c.post(CREATE, json=spec).status_code == 200
    call.assert_called_once()
    call.side_effect = TimeoutError("private upstream details")
    assert b"private upstream" not in c.post(CHAT, json=args).data
    assert not c.post(OPTIONS, json={"key": ""}).json["saved"]
    assert c.post(CHAT, json=args).status_code == 422


def test_anthropic_chat_uses_its_own_verified_secret_and_checks_drafts(app, monkeypatch):
    import io
    import json

    from app import ada

    c = app.test_client()
    c.post("/agent/ada/toggle", data={"enabled": "1"})
    monkeypatch.setattr(ada.openai_images, "check_key", lambda key: (True, ""))
    monkeypatch.setattr(ada.openai_images, "resolve_key", lambda: "shared-openai-key")
    assert c.post(OPTIONS, json={"key": "openai-only"}).json["saved"]
    call = Mock()
    monkeypatch.setattr(ada.urllib.request, "urlopen", call)
    args = {"provider": "anthropic", "prompt": "Design a clock"}
    assert c.post(CHAT, json=args).status_code == 422
    key = "sk-ant-test-key"
    assert c.post(OPTIONS, json={"provider": "openai", "key": key}).status_code == 422
    assert c.post(OPTIONS, json={"provider": "anthropic", "key": "sk-proj-test"}).status_code == 422
    assert c.post(OPTIONS, json={"provider": [], "key": ""}).status_code == 422
    call.assert_not_called()
    call.return_value = io.BytesIO(json.dumps({"id": ada.ANTHROPIC_MODEL}).encode())
    saved = c.post(OPTIONS, json={"provider": "anthropic", "key": key})
    assert saved.json["anthropic"]["saved"] and saved.json["saved"]
    assert saved.cache_control.no_store
    assert key.encode() not in saved.data + c.get("/onboarding/agent").data
    request = call.call_args.args[0]
    assert request.full_url == "https://api.anthropic.com/v1/models/" + ada.ANTHROPIC_MODEL
    assert request.get_method() == "GET" and request.data is None
    assert request.get_header("Authorization") == "Bearer " + key
    call.side_effect = TimeoutError("sensitive details")
    failed = c.post(OPTIONS, json={"provider": "anthropic", "key": "sk-ant-replacement"})
    assert failed.status_code == 422 and b"sensitive details" not in failed.data
    assert b"sensitive details" not in c.post(CHAT, json=args).data
    call.side_effect = None

    def answer(widgets):
        draft = {
            "message": "Try this.",
            "layout": "grid",
            "widgets": widgets,
            "theme": "light",
            "style": "bento",
        }
        result = {
            "content": [{"type": "text", "text": json.dumps(draft)}],
            "stop_reason": "end_turn",
        }
        call.return_value = io.BytesIO(json.dumps(result).encode())
        return c.post(CHAT, json=args)

    reply = answer("clock_word")
    assert c.post(PREVIEW, json=reply.json["spec"]).status_code == 200
    request = call.call_args.args[0]
    assert request.full_url == "https://api.anthropic.com/v1/messages"
    assert request.get_header("Authorization") == "Bearer " + key
    assert request.get_header("Anthropic-version")
    payload = json.loads(request.data)
    assert payload["model"] == ada.ANTHROPIC_MODEL
    assert "You are Tess" in payload["system"]
    assert json.loads(payload["messages"][0]["content"])["request"] == "Design a clock"
    assert payload["output_config"]["format"]["schema"]["additionalProperties"] is False
    assert key.encode() not in request.data + reply.data
    assert answer("invalid-widget").status_code == 422
    removed = c.post(OPTIONS, json={"provider": "anthropic", "key": ""})
    assert not removed.json["anthropic"]["saved"] and removed.json["saved"]
    assert c.post(CHAT, json=args).status_code == 422
