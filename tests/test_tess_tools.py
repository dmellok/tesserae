"""Use real MCP handlers and isolated state. Stub only the remote AI and renderer."""

import io
import json
from unittest.mock import Mock
from urllib.error import HTTPError, URLError

import pytest
from PIL import Image

from app import ada, mcp_api, mcp_docs, mcp_tokens, tess_draft, tess_tools
from app.main import REPO_ROOT, create_app

ACCESS = "/agent/ada/access"
CHAT = "/agent/ada/chat"
STEP = "/agent/ada/step"
OPTIONS = "/agent/ada/options"
TOGGLE = "/agent/ada/toggle"


@pytest.fixture
def app(tmp_path):
    app = create_app(testing=True, data_root=tmp_path, plugins_dir=REPO_ROOT / "plugins")
    app.config["SETTINGS_STORE"].patch_section("experiments", {"mcp": True})
    return app


def connect(app, provider="openai"):
    client = app.test_client()
    client.post(TOGGLE, data={"enabled": "1"})
    resp = client.post(ACCESS, json={"provider": provider, "token_id": "new"})
    assert resp.status_code == 200 and resp.json["active"]
    return client


def function(tool_name, **args):
    return {
        "output": [
            {
                "type": "function_call",
                "call_id": "abc",
                "name": tool_name,
                "arguments": json.dumps(args),
            }
        ]
    }


def propose(client, provider="openai"):
    return client.post(CHAT, json={"tools": True, "provider": provider, "prompt": "Edit my canvas"})


def step(client, prev, action):
    return client.post(STEP, json={"ticket": prev.json["ticket"], "action": action})


def test_all_tools_use_the_same_registry_with_no_server_file_arguments():
    assert tess_tools.registry().keys() == mcp_docs.TOOL_DOCS.keys()
    assert len(tess_tools.registry()) == 45
    for tool in tess_tools.registry().values():
        assert not set(tool.args.model_fields).intersection(("scene_path", "save_path"))


def test_openai_reads_edits_and_verifies_actual_canvas(app, monkeypatch):
    client = connect(app)
    store = app.config["SETTINGS_STORE"]
    token = mcp_tokens.list_tokens(store)[0]
    assert token.token.encode() not in client.get(OPTIONS).data
    pid = client.post("/api/mcp/pages", json={"name": "Kitchen", "w": 800}).json["id"]
    ai = Mock(
        side_effect=[
            function("get_canvas", page_id=pid),
            function("patch_canvas", page_id=pid, patch={"w": 610}),
            function("get_canvas", page_id=pid),
            {
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": "Kitchen is 610 pixels wide."}],
                    }
                ]
            },
        ]
    )
    monkeypatch.setattr(ada, "openai_request", ai)
    read = propose(client)
    assert read.status_code == 200 and not read.json["review"]
    assert {t["name"] for t in ai.call_args.args[0]["tools"]} == set(mcp_docs.TOOL_DOCS) | {
        "ask_design_questions"
    }
    done = step(client, read, "read")
    assert done.json["completed"] == "get_canvas" and not done.json["failed"]
    assert "editor" not in done.json
    edit = step(client, done, "next")
    assert edit.json["review"] and edit.json["arguments"]["patch"] == {"w": 610}
    assert client.get(f"/api/mcp/pages/{pid}/canvas").json["w"] == 800
    assert (
        client.post(
            STEP, json={"ticket": edit.json["ticket"], "action": "approve", "args": {}}
        ).status_code
        == 400
    )
    approved = step(client, edit, "approve")
    assert not approved.json["failed"]
    assert approved.json["editor"] == f"/pages/canvas/c/{pid}"
    assert step(client, edit, "approve").status_code == 422
    verify = step(client, approved, "next")
    finished = step(client, step(client, verify, "read"), "next")
    assert "610" in finished.json["message"]
    sent = ai.call_args.args[0]["input"]
    assert json.loads(sent[-1]["output"])["w"] == 610
    assert token.token not in json.dumps(sent)
    assert mcp_tokens.get_token(store, token.id).last_used_at > 0


@pytest.mark.parametrize(
    "scenario", ["cancel", "auto", "other", "disabled", "revoked", "rotated", "expired", "logout"]
)
def test_pending_writes_cannot_be_forged_or_replayed(app, monkeypatch, scenario):
    client = connect(app)
    ai = Mock(return_value=function("create_canvas_page", name="Do not create"))
    monkeypatch.setattr(ada, "openai_request", ai)
    edit = propose(client)
    store = app.config["SETTINGS_STORE"]
    token = mcp_tokens.list_tokens(store)[0]
    if scenario == "cancel":
        assert step(client, edit, "cancel").json["cancelled"]
    elif scenario == "auto":
        assert step(client, edit, "read").status_code == 422
    elif scenario == "other":
        client = connect(app)
    elif scenario == "disabled":
        store.patch_section("experiments", {"mcp": False})
    elif scenario == "revoked":
        mcp_tokens.revoke_token(store, token.id)
    elif scenario == "rotated":
        mcp_tokens.replace_token(store, token.id)
    elif scenario == "expired":
        app.extensions["tess_runs"][edit.json["ticket"]].expires = 0
    elif scenario == "logout":
        client.post(TOGGLE, data={"enabled": "0"})
        client.post(TOGGLE, data={"enabled": "1"})
    assert step(client, edit, "approve").status_code == 422
    assert not app.config["PAGE_STORE"].list()
    ai.assert_called_once()


def test_mcp_is_opt_in_and_scoped_to_chat_and_provider(app, monkeypatch):
    client = app.test_client()
    ai = Mock(side_effect=AssertionError("no provider call expected"))
    monkeypatch.setattr(ada, "openai_request", ai)
    assert client.post(ACCESS, json={"token_id": "new", "provider": "openai"}).status_code == 403
    assert client.post(STEP, json={}).status_code == 403
    client.post(TOGGLE, data={"enabled": "1"})
    assert propose(client).status_code == 422
    assert client.post(ACCESS, json={"provider": "anthropic", "token_id": "new"}).status_code == 200
    assert propose(client).status_code == 422
    app.config["SETTINGS_STORE"].patch_section("experiments", {"mcp": False})
    assert client.post(ACCESS, json={"token_id": "new", "provider": "openai"}).status_code == 422
    assert propose(client, "anthropic").status_code == 422


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("create_canvas_page", {"name": "x", "unexpected": True}),
        ("get_native_scene", {"device_id": "x", "save_path": "x"}),
        ("set_native_scene", {"device_id": "x", "scene_path": "x"}),
        ("get_canvas", {"page_id": "x/../other"}),
        ("unknown", {}),
    ],
)
def test_tool_input_is_validated_before_review(app, monkeypatch, name, args):
    client = connect(app)
    monkeypatch.setattr(ada, "openai_request", Mock(return_value=function(name, **args)))
    assert propose(client).status_code == 422


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (400, {}, "rejected Tess"),
        (401, {}, "API key"),
        (402, {}, "billing"),
        (403, {}, "permissions"),
        (404, {}, "model selection"),
        (413, {}, "too large"),
        (429, {}, "rate limit"),
        (429, {"details": {"error_code": "enforced_spend_limit_reached"}}, "spending limit"),
        (500, {"type": "timeout_error"}, "timed out"),
        (503, {}, "unavailable"),
        (529, {}, "overloaded"),
    ],
)
def test_claude_errors_never_echo_remote_details(monkeypatch, status, body, expected):
    body["message"] = "private prompt and sk-ant-secret"
    stream = io.BytesIO(json.dumps({"error": body}).encode())
    error = HTTPError("fixture", status, "private reason", {}, stream)
    monkeypatch.setattr(ada.urllib.request, "urlopen", Mock(side_effect=error))
    with pytest.raises(tess_draft.DraftError, match=expected) as exc:
        ada.claude_request("sk-ant-secret", {"messages": []})
    assert f"HTTP {status}" in str(exc.value)
    assert "private" not in str(exc.value) and "sk-ant" not in str(exc.value)
    assert stream.closed


def test_anthropic_failure_reaches_settings_drafts_and_tools(app, monkeypatch):
    client = connect(app, "anthropic")
    key = "sk-ant-secret"
    error = HTTPError("fixture", 401, "private", {}, io.BytesIO(b"private non-JSON"))
    ai = Mock(side_effect=[error, {"data": [{"id": ada.ANTHROPIC_MODEL}]}])
    monkeypatch.setattr(ada, "_anthropic_request", ai)
    failed = client.post(OPTIONS, json={"provider": "anthropic", "key": key})
    assert failed.status_code == 422 and "HTTP 401" in failed.json["error"]
    assert b"private" not in failed.data and key.encode() not in failed.data
    monkeypatch.setattr(ada, "saved_key", lambda name="openai": key if name == "anthropic" else "")
    args = {
        "provider": "anthropic",
        "model": ada.ANTHROPIC_MODEL,
        "prompt": "Create a new E1004 weather dashboard",
    }
    assert (
        ada.ANTHROPIC_MODEL
        in client.get(OPTIONS + "?provider=anthropic").json["anthropic"]["models"]
    )
    for failure, expected in [
        (TimeoutError("private"), "timed out"),
        (URLError(TimeoutError("private")), "timed out"),
        (URLError("private"), "network connection"),
        ({"stop_reason": "max_tokens", "content": []}, "reply limit"),
        ({"stop_reason": "refusal"}, "declined"),
        ({"stop_reason": "model_context_window_exceeded"}, "context window"),
        (
            {"type": "error", "error": {"type": "rate_limit_error", "message": "private"}},
            "rate limit",
        ),
    ]:
        for tools in (False, True):
            ai.side_effect = [failure]
            response = client.post(CHAT, json={**args, "tools": tools})
            assert response.status_code == 422 and expected in response.json["error"]
            assert b"private" not in response.data and key.encode() not in response.data
            assert "completed steps" not in response.json["error"]


def test_anthropic_error_after_tool_preserves_completed_step_warning(app, monkeypatch):
    client = connect(app, "anthropic")
    monkeypatch.setattr(ada, "saved_key", lambda name: "fixture")
    call = {"type": "tool_use", "id": "read1", "name": "list_devices", "input": {}}
    ai = Mock(
        side_effect=[
            {"data": [{"id": ada.ANTHROPIC_MODEL}]},
            {"stop_reason": "tool_use", "content": [call]},
            TimeoutError("private"),
        ]
    )
    monkeypatch.setattr(ada, "_anthropic_request", ai)
    read = propose(client, "anthropic")
    done = step(client, read, "read")
    failed = step(client, done, "next")
    assert failed.status_code == 422
    assert "timed out" in failed.json["error"] and "completed steps" in failed.json["error"]
    assert "private" not in failed.json["error"]
    assert ai.call_count == 3


def test_anthropic_sees_the_rendered_png(app, monkeypatch):
    client = connect(app, "anthropic")
    pid = client.post("/api/mcp/pages", json={"name": "Test"}).json["id"]
    png = io.BytesIO()
    Image.new("RGB", (20, 10), "red").save(png, "PNG")
    monkeypatch.setattr(mcp_api, "_render_png", Mock(return_value=png.getvalue()))
    monkeypatch.setattr(ada, "saved_key", lambda name: "fixture")
    ai = Mock(
        side_effect=[
            {"data": [{"id": "claude-fable-5-2", "display_name": "Claude Fable 5.2"}]},
            {
                "stop_reason": "tool_use",
                "content": [
                    {
                        "type": "tool_use",
                        "name": "render_preview",
                        "id": "call1",
                        "input": {"page_id": pid},
                    }
                ],
            },
            {"stop_reason": "end_turn", "content": [{"type": "text", "text": "Red."}]},
        ]
    )
    monkeypatch.setattr(ada, "_anthropic_request", ai)
    read = client.post(
        CHAT,
        json={
            "tools": True,
            "provider": "anthropic",
            "model": "claude-fable-5-2",
            "prompt": "Preview my canvas",
        },
    )
    result = step(client, read, "read")
    assert result.json["preview"].startswith("data:image/png;base64,")
    assert step(client, result, "next").json["message"] == "Red."
    payload = ai.call_args.args[1]
    assert len(payload["tools"]) == 45
    assert all(c.args[1]["model"] == "claude-fable-5-2" for c in ai.call_args_list[1:])
    assert (
        payload["messages"][-1]["content"][0]["content"][1]["source"]["media_type"] == "image/png"
    )


def test_canvas_elements_are_available_to_tess(app, monkeypatch):
    client = connect(app)
    pid = client.post("/api/mcp/pages", json={"name": "Sample"}).json["id"]
    els = [
        {
            "id": "label",
            "kind": "html",
            "x": 0,
            "y": 0,
            "w": 200,
            "h": 480,
            "html": "<h1>Weather</h1>",
            "css": "h1{color:black}",
        },
        {
            "id": "live",
            "kind": "code",
            "x": 200,
            "y": 0,
            "w": 600,
            "h": 480,
            "html": "<main></main>",
            "sources": [{"name": "weather", "key": "weather_now", "options": {}}],
            "js": "document.querySelector('main').textContent = JSON.stringify(ctx.data.weather)",
        },
    ]
    ai = Mock(
        return_value=function("set_canvas", page_id=pid, canvas={"w": 800, "h": 480, "els": els})
    )
    monkeypatch.setattr(ada, "openai_request", ai)
    pending = client.post(
        CHAT,
        json={
            "provider": "openai",
            "tools": True,
            "prompt": "Build a dashboard with HTML and live weather on my E1002",
        },
    )
    instructions = ai.call_args.args[0]["instructions"]
    assert '"kind":"code"' in instructions and '"kind":"html"' in instructions
    assert "ctx.data" in instructions and "probe_widget_data" in instructions
    assert pending.json["review"] and not app.config["PAGE_STORE"].get(pid).canvas.els
    saved = step(client, pending, "approve")
    assert not saved.json["failed"]
    html, code = app.config["PAGE_STORE"].get(pid).canvas.els
    assert html.html == els[0]["html"] and code.sources[0].name == "weather"
    assert code.js == els[1]["js"]


def test_native_control_panel_uses_scene_guide(app, monkeypatch):
    client = connect(app)
    ai = Mock(return_value=function("native_scene_guide"))
    monkeypatch.setattr(ada, "openai_request", ai)
    pending = client.post(
        CHAT,
        json={"provider": "openai", "tools": True, "prompt": "Design a lighting control panel"},
    )
    instructions = ai.call_args.args[0]["instructions"]
    assert "LVGL" in instructions and "render_native_preview" in instructions
    assert pending.json["tool"] == "native_scene_guide" and not pending.json["review"]
    assert not step(client, pending, "read").json["failed"]
    assert not app.config["PAGE_STORE"].list()


def test_astra_replays_opaque_items_only_to_openai(app, monkeypatch):
    import io

    client = connect(app)
    opaque = {
        "type": "reasoning",
        "id": "rs_fixture",
        "summary": [],
        "encrypted_content": "opaque-fixture",
    }
    call = function("list_pages")["output"][0]
    call["id"] = "fc_fixture"
    reply = {"type": "message", "content": [{"type": "output_text", "text": "No canvases."}]}
    fake = Mock(
        side_effect=[
            io.BytesIO(json.dumps({"output": [opaque, call]}).encode()),
            io.BytesIO(json.dumps({"output": [reply]}).encode()),
        ]
    )
    monkeypatch.setattr(ada.openai_images, "resolve_key", lambda: "sk-fixture")
    monkeypatch.setattr(ada.urllib.request, "urlopen", fake)
    pending = client.post(
        CHAT,
        json={
            "provider": "openai",
            "tools": True,
            "model": "gpt-6.3-astra",
            "prompt": "List my dashboards",
        },
    )
    assert pending.json["tool"] == "list_pages"
    read = step(client, pending, "read")
    answer = step(client, read, "next")
    assert answer.json["message"] == "No canvases."
    assert all(b"opaque-fixture" not in r.data for r in (pending, read, answer))
    assert fake.call_count == 2
    for req in fake.call_args_list:
        body = json.loads(req.args[0].data)
        assert body["model"] == "gpt-6.3-astra" and body["store"] is False
        assert body["reasoning"] == {"effort": "low"}
    sent = json.loads(fake.call_args.args[0].data)["input"]
    assert sent[1:3] == [opaque, call]
    assert sent[-1]["type"] == "function_call_output" and sent[-1]["call_id"] == call["call_id"]


def test_long_tool_run_can_reach_review_and_stop_after_twelve_calls(app, monkeypatch):
    client = connect(app)
    responses = []
    for index in range(18):
        read = function("list_pages")
        read["output"][0]["call_id"] = f"read{index}"
        responses.append(read)
    ai = Mock(side_effect=[*responses, function("create_canvas_page", name="Stop here")])
    monkeypatch.setattr(ada, "openai_request", ai)
    pending = propose(client)
    for _ in responses:
        assert not pending.json["review"]
        done = step(client, pending, "read")
        assert done.json["completed"] == "list_pages" and not done.json["failed"]
        pending = step(client, done, "next")
    assert pending.json["review"] and pending.json["tool"] == "create_canvas_page"
    assert step(client, pending, "cancel").json["cancelled"]
    assert not app.config["PAGE_STORE"].list()
    assert ai.call_count == 19


def test_long_mcp_markdown_reply_reaches_the_next_turn(app, monkeypatch):
    client = connect(app)
    message = "## HomeOS 95\n\n```text\n" + ("│" + " " * 34 + "│\n") * 45 + "```\n\n**Complete.**"
    ai = Mock(
        return_value={
            "output": [{"type": "message", "content": [{"type": "output_text", "text": message}]}]
        }
    )
    monkeypatch.setattr(ada, "openai_request", ai)
    assert propose(client).json["message"] == message
    history = [{"role": "user", "text": "Sketch HomeOS"}, {"role": "assistant", "text": message}]
    response = client.post(
        CHAT, json={"provider": "openai", "tools": True, "prompt": "Refine it", "history": history}
    )
    assert response.status_code == 200
    assert ai.call_args.args[0]["input"][-2]["content"] == message


def _reference(width=48):
    import base64

    image = io.BytesIO()
    Image.new("RGB", (width, 24), "red").save(image, "JPEG", comment=b"private metadata")
    return base64.b64encode(image.getvalue()).decode()


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("tools", [False, True])
def test_reference_questions_are_read_only_and_answers_reach_the_design(
    app, monkeypatch, provider, tools
):
    import base64

    client = connect(app, provider)
    questions = {
        "questions": [{"question": "What should stand out?", "choices": ["Schedule", "Weather"]}]
    }
    reply = {"message": "Design ready", "widgets": "", "layout": "", "theme": "", "style": ""}
    requests = []

    def remote(payload, **kwargs):
        requests.append(payload)
        text = (
            json.dumps(questions)
            if len(requests) == 1
            else "Design ready"
            if tools
            else json.dumps(reply)
        )
        if provider == "openai":
            return {
                "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]
            }
        return {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn"}

    monkeypatch.setattr(ada, "openai_request", remote)
    monkeypatch.setattr(ada, "_anthropic_request", lambda key, payload: remote(payload))
    monkeypatch.setattr(
        ada,
        "claude_access",
        lambda model: ("fake", ada.ClaudeModel(label="Claude", structured=True, max_tokens=4096)),
    )
    body = {
        "provider": provider,
        "tools": tools,
        "prompt": "Design a dashboard",
        "images": [_reference()],
    }
    response = client.post(CHAT, json={**body, "guide": True})
    assert response.json == questions
    assert "tools" not in requests[0] and not app.extensions.get("tess_runs")
    assert response.cache_control.no_store
    result = client.post(
        CHAT,
        json={**body, "answers": [{"question": "What should stand out?", "answer": "Weather"}]},
    )
    assert result.json == {"message": "Design ready", "spec": None}
    assert ("tools" in requests[1]) == tools
    for i, payload in enumerate(requests):
        content = payload["input" if provider == "openai" else "messages"][-1]["content"]
        assert "Design a dashboard" in content[0]["text"]
        if i:
            assert "What should stand out? Weather" in content[0]["text"]
        if provider == "openai":
            assert content[1]["type"] == "input_image"
            data = content[1]["image_url"].split(",")[1]
        else:
            assert content[1]["source"]["media_type"] == "image/jpeg"
            data = content[1]["source"]["data"]
        decoded = base64.b64decode(data)
        assert b"private metadata" not in decoded
        assert Image.open(io.BytesIO(decoded)).size == (48, 24)


def test_reference_images_fail_closed_before_provider(app, monkeypatch):
    client = connect(app)
    contact = Mock(side_effect=AssertionError("unexpected call"))
    monkeypatch.setattr(ada, "openai_request", contact)
    for images in [
        ["https://example.org/image.jpg"],
        ["YWJj"],
        [_reference(1281)],
        [_reference()] * 4,
    ]:
        response = client.post(
            CHAT, json={"provider": "openai", "prompt": "design", "images": images}
        )
        assert response.status_code in (400, 422)
        assert images[0] not in response.text
    assert (
        client.post(
            CHAT, json={"provider": "ai_task.test", "prompt": "design", "images": [_reference()]}
        ).status_code
        == 422
    )
    assert (
        client.post(
            CHAT,
            json={
                "provider": "openai",
                "prompt": "design",
                "answers": [{"question": "?", "answer": "x" * 241}],
            },
        ).status_code
        == 400
    )
    contact.assert_not_called()


def test_design_questions_require_real_choices(app, monkeypatch):
    client = connect(app)
    bad = {"questions": [{"question": "Pick one", "choices": ["A", " a "]}]}
    monkeypatch.setattr(ada, "_openai", Mock(return_value=bad))
    response = client.post(CHAT, json={"provider": "openai", "prompt": "design", "guide": True})
    assert response.status_code == 422 and "questions" in response.json["error"]


def test_tess_can_ask_before_mcp_even_without_explicit_guide(app, monkeypatch):
    client = connect(app)
    questions = {"questions": [{"question": "What comes first?", "choices": ["Clock", "Agenda"]}]}
    ai = Mock(
        side_effect=[
            function("ask_design_questions", **questions),
            function("create_canvas_page", name="Week"),
        ]
    )
    monkeypatch.setattr(ada, "openai_request", ai)
    body = dict(provider="openai", prompt="Something for my kitchen", tools=True)
    assert client.post(CHAT, json=body).json == questions
    assert not app.extensions.get("tess_runs")
    # Skipping every question still ends the brief. Writes need ordinary approval.
    result = client.post(CHAT, json={**body, "answers": []})
    assert result.json["review"] and result.json["tool"] == "create_canvas_page"
    assert all(t["name"] != "ask_design_questions" for t in ai.call_args.args[0]["tools"])
