"""Tess drafts preview sample data and save as independent Canvas dashboards."""

from itertools import combinations
from unittest.mock import Mock

import pytest

from app import tess_draft
from app.main import REPO_ROOT, create_app
from app.state.page_store import Page

PREVIEW = "/agent/ada/canvas/preview"
CREATE = "/agent/ada/canvas/create"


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
    cells = tess_draft.boxes(w, h, count, focus)
    assert len(cells) == count
    assert sum(a * b for _, _, a, b in cells) == w * h
    for x, y, a, b in cells:
        assert 0 <= x < x + a <= w and 0 <= y < y + b <= h
    for (x, y, a, b), (p, q, c, d) in combinations(cells, 2):
        assert x + a <= p or p + c <= x or y + b <= q or q + d <= y


def test_canvas_revision_and_save(app, monkeypatch, ha):
    c = app.test_client()
    store = app.config["PAGE_STORE"]
    assert c.post(PREVIEW, json={}).status_code == 403
    c.post("/agent/ada/toggle", data={"enabled": "1"})
    result = ha.return_value["service_response"]["data"]
    result.update(message="First draft.", widgets="clock_word,weather_forecast,calendar_day")
    draft = c.post(
        CHAT, json={"provider": "ai_task.test", "prompt": "word clock, weather forecast and agenda"}
    ).json["spec"]["draft"]
    assert draft["widgets"] == ["clock_word", "weather_forecast", "calendar_day"]
    result.update(message="Updated.", widgets="clock_sunrise_sunset,clock_word,weather_forecast")
    spec = c.post(
        CHAT,
        json={
            "provider": "ai_task.test",
            "draft": draft,
            "prompt": "remove agenda and add sunrise then make sunrise larger, dark mono",
        },
    ).json["spec"]
    from app import composer

    monkeypatch.setattr(
        composer, "_resolved_options", Mock(side_effect=AssertionError("live lookup"))
    )
    r = c.post(PREVIEW, json=spec)
    assert r.status_code == 200 and r.cache_control.no_store
    assert 'data-plugin="clock_sunrise_sunset"' in r.json["html"]
    assert len(store.list()) == 1
    r = c.post(CREATE, json={**spec, "name": "Morning", "width": 480, "height": 800})
    assert r.status_code == 200 and "/canvas/c/" in r.json["url"]
    p = store.get(r.json["url"].split("/")[-1])
    assert p.name == "Morning" and p.canvas.theme == "dark" and p.canvas.style == "mono"
    assert (p.canvas.w, p.canvas.h) == (480, 800)
    assert p.layout_kind == "canvas" and not p.cells
    assert [e.widget for e in p.canvas.els] == [
        "clock_sunrise_sunset",
        "clock_word",
        "weather_forecast",
    ]
    assert p.device_ids == [] and p.refresh_minutes == 0
    assert store.get("old").name == "Keep me"
    app.config["SETTINGS_STORE"].patch_section("experiments", {"composer": False})
    assert c.post(CREATE, json=spec).status_code == 422
    assert len(store.list()) == 2


@pytest.mark.parametrize(
    "prompt,reason",
    [
        (
            "Build my E1002 a dynamic horizon on the left, weather top right and schedule bottom right",
            "Code element",
        ),
        ("No I want you to build this via the canvas editor using a html element", "static"),
        ("Create a control panel for my lights", "LVGL"),
        ("Make my native scene dark", "LVGL"),
    ],
)
def test_custom_layout_needs_tools_without_provider_or_grid_fallback(
    app, monkeypatch, prompt, reason
):
    from app import ada

    c = app.test_client()
    c.post("/agent/ada/toggle", data={"enabled": "1"})
    provider = Mock(side_effect=AssertionError("unexpected request"))
    monkeypatch.setattr(ada, "_openai", provider)
    for source in ("openai", "anthropic", "ai_task.test"):
        result = c.post(CHAT, json={"prompt": prompt, "provider": source}).json
        assert result["setup_tools"] and result["spec"] is None
        assert reason in result["message"] and "MCP tools" in result["message"]
    assert len(app.config["PAGE_STORE"].list()) == 1


def test_reject_invalid_edits(app):
    c = app.test_client()
    c.post("/agent/ada/toggle", data={"enabled": "1"})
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


def test_chat_requires_explicit_provider_and_rejects_retired_local(app, ha):
    c = app.test_client()
    c.post("/agent/ada/toggle", data={"enabled": "1"})
    assert c.post(CHAT, json={"prompt": "weather"}).status_code == 400
    for prompt in ("weather", "How do I pair a display?", "make a control panel"):
        response = c.post(CHAT, json={"prompt": prompt, "provider": "local"})
        assert response.status_code == 422
        assert "Choose OpenAI" in response.json["error"]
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
    assert req.get_header("Authorization") == "Bearer synthetic-secret"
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
    call.return_value = io.BytesIO(
        json.dumps(
            {"data": [{"id": ada.ANTHROPIC_MODEL, "display_name": "Claude Haiku 5.5"}]}
        ).encode()
    )
    saved = c.post(OPTIONS, json={"provider": "anthropic", "key": key})
    assert saved.json["anthropic"]["saved"] and saved.json["saved"]
    assert saved.cache_control.no_store
    assert key.encode() not in saved.data + c.get("/onboarding/agent").data
    request = call.call_args.args[0]
    assert request.full_url == "https://api.anthropic.com/v1/models?limit=100"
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


@pytest.mark.parametrize("provider", ["openai", "anthropic", "ai_task.test"])
def test_pairing_prompt_works_locally_even_with_an_unavailable_provider(
    app, ha, monkeypatch, provider
):
    from app import ada

    c = app.test_client()
    c.post("/agent/ada/toggle", data={"enabled": "1"})
    external = Mock(side_effect=AssertionError("Pairing should not leave the server"))
    monkeypatch.setattr(ada.urllib.request, "urlopen", external)
    response = c.post(CHAT, json={"provider": provider, "prompt": "How do I pair a display?"})
    assert response.status_code == 200 and response.json["pairing_help"]
    assert "USB setup" in response.json["message"] and "Safari" in response.json["message"]
    assert response.json["spec"] is None
    external.assert_not_called()
    ha.assert_not_called()


@pytest.mark.parametrize(
    ("status", "code", "notice"),
    [
        (401, "invalid_api_key", "rejected the API key"),
        (403, "insufficient_permissions", "write to Responses"),
        (404, "model_not_found", "gpt-4.1-mini"),
        (429, "insufficient_quota", "quota"),
        (429, "credit_balance_exhausted", "credits"),
        (429, "project_spend_limit_exceeded", "spending"),
        (429, "rate_limit_exceeded", "rate limit"),
        (503, "server_error", "temporarily unavailable"),
    ],
)
def test_openai_test_diagnoses_failure_without_disclosing_details_or_saving(
    app, monkeypatch, status, code, notice
):
    import io
    import json
    from urllib.error import HTTPError

    from app import ada

    c = app.test_client()
    c.post("/agent/ada/toggle", data={"enabled": "1"})
    monkeypatch.setattr(ada.openai_images, "resolve_key", lambda: "shared-key")

    def fail(req, timeout):
        assert req.full_url.endswith("/responses")
        body = json.dumps({"error": {"code": code, "message": "sensitive upstream data"}}).encode()
        raise HTTPError(req.full_url, status, "sensitive reason", {}, io.BytesIO(body))

    monkeypatch.setattr(ada.urllib.request, "urlopen", fail)
    for route, body in [
        (OPTIONS, {"test": True, "key": "sk-fixture"}),
        (OPTIONS, {"test": True}),
        (CHAT, {"provider": "openai", "prompt": "Weather and clock"}),
    ]:
        reply = c.post(route, json=body)
        assert reply.status_code == 422 and notice in reply.json["error"]
        assert b"sensitive" not in reply.data and b"sk-fixture" not in reply.data
    assert not c.get(OPTIONS).json["saved"]


@pytest.mark.parametrize(
    "model,effort", [("gpt-4.1-mini", None), ("gpt-5.4-mini", "none"), ("gpt-6.3-astra", "low")]
)
def test_openai_chat_probe_checks_structured_reply_with_no_personal_data(
    app, monkeypatch, model, effort
):
    import io
    import json

    from app import ada

    c = app.test_client()
    c.post("/agent/ada/toggle", data={"enabled": "1"})
    params = {"test": True, "key": "sk-test", "provider": "openai", "model": model}
    call = Mock()
    monkeypatch.setattr(ada.urllib.request, "urlopen", call)
    for bad in ({"model": "unlisted"}, {"model": None}, {"key": ""}, {"provider": "anthropic"}):
        assert c.post(OPTIONS, json={**params, **bad}).status_code in (400, 422)
    call.assert_not_called()
    for raw in (
        b"{}",
        b"not json",
        b'{"status":"incomplete"}',
        b'{"output":[{"type":"message","content":[{"type":"refusal"}]}]}',
    ):
        call.return_value = io.BytesIO(raw)
        assert c.post(OPTIONS, json=params).status_code == 422
        assert not c.get(OPTIONS).json["saved"]
    answer = {k: "" for k in ada.FIELDS}
    answer["message"] = "OK"
    call.return_value = io.BytesIO(
        json.dumps(
            {
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": json.dumps(answer)}],
                    }
                ]
            }
        ).encode()
    )
    saved = c.post(OPTIONS, json=params)
    assert saved.json["saved"] and b"sk-test" not in saved.data
    req = call.call_args.args[0]
    assert (
        req.full_url == "https://api.openai.com/v1/responses"
        and req.get_header("Authorization") == "Bearer sk-test"
    )
    payload = json.loads(req.data)
    assert payload["model"] == params["model"] and payload["store"] is False
    assert payload.get("reasoning", {}).get("effort") == effort
    assert payload["max_output_tokens"] == (2048 if model == "gpt-6.3-astra" else 700)
    assert json.loads(payload["input"]) == {"request": "Connection test"}
    assert payload["text"]["format"]["schema"] == ada._reply_schema()
    assert b"sk-test" not in req.data
    call.side_effect = TimeoutError()
    assert c.post(OPTIONS, json={**params, "key": "replacement"}).status_code == 422
    with app.app_context():
        assert ada.saved_key() == "sk-test"


def test_claude_discovery_paginates_and_rechecks_on_key_change(app, monkeypatch):
    import json

    from app import ada

    client = app.test_client()
    client.post("/agent/ada/toggle", data={"enabled": "1"})
    first = {
        "data": [
            {
                "id": "claude-fable-5-2",
                "display_name": "Claude Fable 5.2",
                "max_tokens": 128000,
                "capabilities": {"structured_outputs": {"supported": False}},
            }
        ],
        "has_more": True,
        "last_id": "claude-fable-5-2",
    }
    second = {
        "data": [
            {"id": "claude-opus-5-6", "display_name": "Claude Opus 5.6"},
            {"id": "claude-retired", "lifecycle": "retired"},
            {"id": "unrelated"},
        ]
    }
    ai = Mock(
        side_effect=[
            first,
            second,
            {
                "stop_reason": "end_turn",
                "content": [
                    {"type": "thinking"},
                    {"type": "text", "text": json.dumps({"message": "Hi", "widgets": ""})},
                ],
            },
            second,
        ]
    )
    monkeypatch.setattr(ada, "_anthropic_request", ai)
    saved = client.post(OPTIONS, json={"provider": "anthropic", "key": "sk-ant-first"})
    assert saved.json["anthropic"]["models"] == {
        "claude-fable-5-2": "Claude Fable 5.2",
        "claude-opus-5-6": "Claude Opus 5.6",
    }
    assert ai.call_args.kwargs == {"after_id": "claude-fable-5-2"}
    assert client.get(OPTIONS + "?provider=anthropic").json["anthropic"] == saved.json["anthropic"]
    args = {"provider": "anthropic", "prompt": "Hello", "model": "claude-fable-5-2"}
    assert client.post(CHAT, json={**args, "model": "claude-unknown"}).status_code == 422
    assert ai.call_count == 2
    assert client.post(CHAT, json=args).json["message"] == "Hi"
    payload = ai.call_args.args[1]
    assert payload["model"] == "claude-fable-5-2" and "output_config" not in payload
    assert "JSON" in payload["system"]
    assert (
        client.post(OPTIONS, json={"provider": "anthropic", "key": "sk-ant-next"}).status_code
        == 200
    )
    assert client.post(CHAT, json=args).status_code == 422
    assert ai.call_count == 4


def test_illustrated_starters_create_editable_copies_without_ai(app):
    from app import page_assets

    c = app.test_client()
    c.post("/agent/ada/toggle", data={"enabled": "1"})
    pages = app.config["PAGE_STORE"]
    assert c.post(CREATE, json={"starter": "../fuji0"}).status_code == 400
    for key in ("fuji", "peak", "garden", "solar"):
        for variant in (0, 1):
            body = {"starter": key + str(variant)}
            before = len(pages.list())
            preview = c.post(PREVIEW, json=body).json
            assert len(pages.list()) == before
            assert (preview["width"], preview["height"]) == (
                (480, 800) if key == "solar" else (800, 480)
            )
            page = pages.get(c.post(CREATE, json=body).json["url"].split("/")[-1])
            assert page and not page.device_ids and page.layout_kind == "canvas"
            assert page.canvas.bg_image.startswith("/page-assets/" + page.id + "/")
            assert page_assets.list_assets(app.config["DATA_ROOT"], page.id)
            assert {el.kind for el in page.canvas.els} == {"text", "rect"}
            assert len({el.id for el in page.canvas.els}) == len(page.canvas.els)
            assert len(pages.list()) == before + 1


def test_successful_tess_reply_marks_only_a_flag(app, monkeypatch):
    from app import ada, heartbeat, online

    monkeypatch.setattr(online, "online_enabled", lambda _: True)
    monkeypatch.setattr(ada, "reply", lambda _: {"message": "Example reply"})
    client = app.test_client()
    client.post("/agent/ada/toggle", data={"enabled": "1"})
    response = client.post(CHAT, json={"prompt": "Private text", "provider": "local_model"})
    assert response.status_code == 200
    assert heartbeat._pending(app) == {"tess", "tess_local"}
