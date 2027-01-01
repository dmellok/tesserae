"""Local models use a real loopback HTTP fixture. No external inference or keys."""

import base64
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock

import pytest
from PIL import Image

from app import ada, net_guard, tess_draft, tess_local
from app.main import REPO_ROOT, create_app

OPTIONS = "/agent/ada/options"
CHAT = "/agent/ada/chat"
ACCESS = "/agent/ada/access"
STEP = "/agent/ada/step"
PROVIDER = "local_model"
MODEL = "fixture:8b"


@pytest.fixture
def app(tmp_path):
    app = create_app(testing=True, data_root=tmp_path, plugins_dir=REPO_ROOT / "plugins")
    app.config["SETTINGS_STORE"].patch_section("experiments", {"mcp": True})
    return app


@pytest.fixture
def client(app):
    client = app.test_client()
    client.post("/agent/ada/toggle", data={"enabled": "1"})
    return client


@pytest.fixture
def server():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.respond(None)

        def do_POST(self):
            self.respond(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))

        def respond(self, payload):
            http.calls.append((self.path, self.headers.get("Authorization"), payload))
            self.send_response(http.status)
            if http.status == 302:
                self.send_header("Location", "/other")
            self.end_headers()
            if http.status != 200:
                self.wfile.write(b"private API details")
            elif payload is None:
                self.wfile.write(json.dumps({"data": [{"id": m} for m in http.models]}).encode())
            else:
                message = {"role": "assistant", **http.replies.pop(0)}
                self.wfile.write(json.dumps({"choices": [{"message": message}]}).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as http:
        http.calls, http.replies, http.status = [], [], 200
        http.models = [MODEL, "remote:cloud", "other"]
        http.url = f"http://127.0.0.1:{http.server_port}"
        thread = threading.Thread(target=http.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield http
        finally:
            http.shutdown()
            thread.join()


def connect(client, server, key=""):
    response = client.post(
        OPTIONS, json={"provider": PROVIDER, "url": server.url + "/v1/", "key": key}
    )
    assert response.status_code == 200 and response.cache_control.no_store, response.json
    if key:
        assert key.encode() not in response.data
    config = response.json[PROVIDER]
    assert config["url"] == server.url + "/v1"
    assert set(config["models"]) == {MODEL, "other"}
    return {"provider": PROVIDER, "connection_id": config["connection_id"], "model": MODEL}


def test_local_draft_uses_server_api_and_validates_widgets(client, server, monkeypatch):
    monkeypatch.setattr("app.ada.saved_key", lambda *args: "cloud-only-key")
    args = connect(client, server)
    assert server.calls == [("/v1/models", None, None)]
    draft = {
        "message": "Clock",
        "widgets": "clock_word",
        "layout": "focus",
        "style": "bento",
        "theme": "light",
    }
    server.replies = [
        {"content": json.dumps(draft)},
        {"content": json.dumps(dict(draft, widgets="invalid"))},
    ]
    args.update(prompt="Design a clock")
    response = client.post(CHAT, json=args)
    assert response.json["spec"]["draft"]["widgets"] == ["clock_word"]
    path, auth, payload = server.calls[-1]
    assert path == "/v1/chat/completions" and auth is None
    assert payload["model"] == MODEL and not payload["stream"]
    assert payload["response_format"]["type"] == "json_schema" and "tools" not in payload
    # A server can enforce the schema without showing it to the model.
    system = payload["messages"][0]["content"]
    assert all(rule in system for rule in ada.FIELDS.values())
    fields = payload["response_format"]["json_schema"]["schema"]["properties"]
    assert fields["layout"]["enum"] == list(tess_draft.LAYOUTS)
    assert fields["style"]["enum"] == list(tess_draft.STYLES)
    assert fields["theme"]["enum"] == list(tess_draft.THEMES)
    assert not any("enum" in fields[name] for name in ("message", "widgets"))
    assert "cloud-only-key" not in json.dumps(payload)
    assert client.post(CHAT, json=args).status_code == 422
    assert client.post(CHAT, json=dict(args, model="unlisted")).status_code == 422
    assert client.post(CHAT, json=dict(args, url=server.url)).status_code == 400
    assert len(server.calls) == 3


def test_local_reference_and_design_questions(client, server):
    args = connect(client, server)
    buf = io.BytesIO()
    Image.new("RGB", (32, 32)).save(buf, "JPEG")
    question = {"question": "Which layout?", "choices": ["Clock", "Weather"]}
    server.replies = [{"content": json.dumps({"questions": [question]})}]
    args.update(
        prompt="Plan my screen", guide=True, images=[base64.b64encode(buf.getvalue()).decode()]
    )
    result = client.post(CHAT, json=args)
    assert result.json["questions"] == [question]
    content = server.calls[-1][-1]["messages"][-1]["content"]
    assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_local_mcp_honors_approval_and_replays_only_selected_call(client, server, app):
    args = connect(client, server, "local-credential")
    args.update(prompt="Create a dashboard", tools=True)
    assert client.post(CHAT, json=args).status_code == 422
    grant = {"provider": PROVIDER, "connection_id": args["connection_id"], "token_id": "new"}
    assert client.post(ACCESS, json=grant).status_code == 200
    call = {
        "type": "function",
        "id": "abc",
        "function": {"name": "create_canvas_page", "arguments": '{"name":"Sample"}'},
    }
    server.replies = [{"tool_calls": [call, call]}, {"tool_calls": [call]}, {"content": "Created."}]
    assert client.post(CHAT, json=args).status_code == 422
    pending = client.post(CHAT, json=args).json
    assert pending["review"] and not app.config["PAGE_STORE"].list()
    assert server.calls[-1][2]["tools"][0]["function"]["parameters"]
    approved = client.post(STEP, json={"ticket": pending["ticket"], "action": "approve"}).json
    assert approved["completed"] == "create_canvas_page" and not approved["failed"]
    result = client.post(STEP, json={"ticket": approved["ticket"], "action": "next"})
    assert result.json["message"] == "Created."
    messages = server.calls[-1][2]["messages"]
    assert messages[-2]["tool_calls"][0]["id"] == messages[-1]["tool_call_id"] == "abc"
    assert messages[-1]["role"] == "tool"
    assert all(auth == "Bearer local-credential" for _, auth, _ in server.calls)
    assert len(app.config["PAGE_STORE"].list()) == 1


def test_local_connection_change_invalidates_other_sessions(app, client, server):
    args = connect(client, server, "private-key")
    args.update(prompt="Create a page", tools=True)
    grant = {"provider": PROVIDER, "connection_id": args["connection_id"], "token_id": "new"}
    assert client.post(ACCESS, json=grant).status_code == 200
    server.replies = [
        {
            "tool_calls": [
                {"function": {"name": "create_canvas_page", "arguments": {"name": "Test"}}}
            ]
        }
    ]
    pending = client.post(CHAT, json=args).json
    other = app.test_client()
    other.post("/agent/ada/toggle", data={"enabled": "1"})
    connect(other, server)
    assert server.calls[-1][1] is None
    assert (
        client.post(STEP, json={"ticket": pending["ticket"], "action": "approve"}).status_code
        == 422
    )
    assert not app.config["PAGE_STORE"].list()
    assert client.post(CHAT, json=dict(args, tools=False)).status_code == 422
    assert not client.get(OPTIONS).json["mcp"]["active"]
    assert len(server.calls) == 3


def test_refresh_disconnect_and_no_redirect_or_secret_disclosure(client, server):
    args = connect(client, server, "secret-fixture")
    server.status = 302
    assert client.post(OPTIONS, json=dict(args, refresh=True)).status_code == 422
    assert len(server.calls) == 2
    server.status = 401
    error = client.post(CHAT, json=dict(args, prompt="Hello"))
    assert error.status_code == 422 and b"private" not in error.data
    server.status = 200
    server.models.append("added")
    updated = client.post(OPTIONS, json=dict(args, refresh=True))
    assert "added" in updated.json[PROVIDER]["models"] and b"secret-fixture" not in updated.data
    assert server.calls[-1][1] == "Bearer secret-fixture"
    removed = client.post(OPTIONS, json=dict(args, disconnect=True))
    assert not removed.json[PROVIDER]["saved"] and not removed.json[PROVIDER]["has_key"]
    assert client.post(CHAT, json=dict(args, prompt="Hello")).status_code == 422


@pytest.mark.parametrize(
    "url",
    [
        "https://user:pass@localhost",
        "file:///tmp",
        "http://localhost/api",
        "http://localhost?a=b",
        "http://localhost#x",
        "http://localhost:0",
    ],
)
def test_bad_server_urls_never_connect(monkeypatch, url):
    dial = Mock(side_effect=AssertionError("unexpected request"))
    monkeypatch.setattr(net_guard, "local_connection", dial)
    with pytest.raises(tess_local.DraftError):
        tess_local._request(url, "")
    dial.assert_not_called()


@pytest.mark.parametrize(
    "addresses", [["8.8.8.8"], ["127.0.0.1", "8.8.8.8"], ["169.254.169.254"], ["::"]]
)
def test_local_address_policy_rejects_mixed_or_nonlocal_dns(monkeypatch, addresses):
    monkeypatch.setattr(net_guard, "resolve_checked", lambda *a, **kw: addresses)
    with pytest.raises(net_guard.BlockedURLError):
        net_guard.local_connection("fixture.example", 80, tls=False, timeout=5)


def test_local_chat_test_sends_only_a_sample(client, server):
    args = connect(client, server)
    sample = {"message": "OK", "widgets": "", "layout": "", "theme": "", "style": ""}
    server.replies = [{"content": json.dumps(sample)}, {"content": "invalid"}]
    response = client.post(OPTIONS, json=dict(args, test=True))
    assert response.status_code == 200
    payload = server.calls[-1][-1]
    assert json.loads(payload["messages"][-1]["content"]) == {"request": "Connection test"}
    assert "tools" not in payload and "response_format" in payload
    assert client.post(OPTIONS, json=dict(args, test=True)).status_code == 422


def test_local_timeout_and_bad_reply_are_sanitized(client, server, monkeypatch):
    args = connect(client, server)
    request = dict(args, prompt="hello")
    server.replies = [{"content": "private details"}]
    failed = client.post(CHAT, json=request)
    assert failed.status_code == 422 and "structured JSON" in failed.json["error"]
    assert b"private details" not in failed.data
    monkeypatch.setattr(
        net_guard, "local_connection", Mock(side_effect=TimeoutError("private details"))
    )
    failed = client.post(CHAT, json=request)
    assert failed.status_code == 422 and "timed out" in failed.json["error"]
    assert b"private details" not in failed.data
