"""The Agent page: connecting an AI agent, and what it has done.

Covers the per-agent instructions (``app.agent_clients``), the page's two
faces (nothing connected, connected), the token that is shown once, the state
the page polls for, and the setup wizard's agent route.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from app import agent_clients
from app.main import REPO_ROOT, create_app

URL = "http://192.0.2.10:8765"
BRIDGE = {"User-Agent": "tesserae-mcp/0.25.0"}


@pytest.fixture
def app(tmp_path: Path) -> Flask:
    a = create_app(
        testing=False,
        data_root=tmp_path,
        plugins_dir=REPO_ROOT / "plugins",
        renderers_dir=REPO_ROOT / "renderers",
    )
    a.config["TESTING"] = True
    a.config["SETTINGS_STORE"].patch_section("experiments", {"mcp": True})
    return a


def _admin(app: Flask) -> Any:
    client = app.test_client()
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    return client


def _app_section(app: Flask) -> dict[str, Any]:
    return dict(app.config["SETTINGS_STORE"].get_section("app"))


# -- the instructions themselves ----------------------------------------


def test_every_agent_gets_the_address_and_the_token() -> None:
    found = agent_clients.snippets(URL, "tok-123")

    assert [s.key for s in found] == [
        "claude-code",
        "claude-desktop",
        "codex",
        "gemini-cli",
        "kimi-code",
        "cursor",
        "vscode",
        "windsurf",
        "opencode",
        "other",
    ]
    for s in found:
        assert URL in s.code, s.key
        assert "tok-123" in s.code, s.key
        assert "tesserae-mcp" in s.code, s.key


def test_an_agent_on_the_same_computer_gets_no_token_line() -> None:
    for s in agent_clients.snippets("http://127.0.0.1:8765", None):
        assert "TESSERAE_MCP_TOKEN" not in s.code, s.key
        assert "http://127.0.0.1:8765" in s.code, s.key


def test_the_commands_use_each_agents_own_flags() -> None:
    by_key = {s.key: s for s in agent_clients.snippets(URL, "tok-123")}

    assert "claude mcp add tesserae \\\n  -e TESSERAE_URL=" in by_key["claude-code"].code
    assert "codex mcp add tesserae \\\n  --env TESSERAE_URL=" in by_key["codex"].code
    assert "kimi mcp add --transport stdio tesserae \\\n  -e " in by_key["kimi-code"].code
    for key in ("claude-code", "codex", "kimi-code"):
        assert by_key[key].code.startswith(agent_clients.INSTALL_COMMAND + "\n"), key
        assert by_key[key].code.endswith("-- tesserae-mcp"), key


def test_the_files_are_json_in_each_agents_own_shape() -> None:
    by_key = {s.key: s for s in agent_clients.snippets(URL, "tok-123")}
    env = {"TESSERAE_URL": URL, "TESSERAE_MCP_TOKEN": "tok-123"}

    for key in ("claude-desktop", "gemini-cli", "cursor", "windsurf"):
        doc = json.loads(by_key[key].code)
        assert doc == {"mcpServers": {"tesserae": {"command": "tesserae-mcp", "env": env}}}, key
    assert json.loads(by_key["vscode"].code) == {
        "servers": {"tesserae": {"type": "stdio", "command": "tesserae-mcp", "env": env}}
    }
    assert json.loads(by_key["opencode"].code) == {
        "mcp": {"tesserae": {"type": "local", "command": ["tesserae-mcp"], "environment": env}}
    }


# -- the page, nothing connected ----------------------------------------


def test_agent_is_in_the_sidebar(app: Flask) -> None:
    html = _admin(app).get("/settings/about").get_data(as_text=True)

    assert 'href="/agent"' in html
    assert "<span>Agent</span>" in html


def test_page_offers_the_connect_steps_until_an_agent_calls(app: Flask) -> None:
    html = _admin(app).get("/agent").get_data(as_text=True)

    assert "Connect an agent" in html
    assert "Waiting for your agent to connect" in html
    for label in ("Claude Code", "Codex", "Gemini CLI", "Kimi Code", "OpenCode"):
        assert label in html
    # No token has been made, so the text carries the placeholder, escaped.
    assert "TESSERAE_MCP_TOKEN=&lt;your-token&gt;" in html
    assert "Create a token" in html


def test_a_new_token_is_written_into_the_text_once(app: Flask) -> None:
    client = _admin(app)

    resp = client.post("/settings/system/mcp/regenerate", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.location.endswith("/agent")
    token = _app_section(app)["mcp_token_secret"]
    assert token

    first = client.get("/agent").get_data(as_text=True)
    assert f"TESSERAE_MCP_TOKEN={token}" in first
    assert "A new token is in the text below" in first

    second = client.get("/agent").get_data(as_text=True)
    assert token not in second
    assert "TESSERAE_MCP_TOKEN=&lt;your-token&gt;" in second
    assert "Make a new token" in second


def test_show_token_writes_the_same_token_in_for_one_load(app: Flask) -> None:
    client = _admin(app)
    client.post("/settings/system/mcp/regenerate")
    token = _app_section(app)["mcp_token_secret"]
    client.get("/agent")  # the load that shows the new token uses it up

    hidden = client.get("/agent").get_data(as_text=True)
    assert token not in hidden
    assert "Show token" in hidden

    resp = client.post(
        "/settings/system/mcp/show", data={"next": "/agent?connect=1"}, follow_redirects=False
    )
    assert resp.status_code == 302
    assert resp.location.endswith("/agent?connect=1")
    # Showing it makes no new one: an agent already set up keeps working.
    assert _app_section(app)["mcp_token_secret"] == token

    shown = client.get("/agent?connect=1").get_data(as_text=True)
    assert f"TESSERAE_MCP_TOKEN={token}" in shown
    assert "Your token is in the text below" in shown
    assert "A new token" not in shown

    after = client.get("/agent?connect=1").get_data(as_text=True)
    assert token not in after


def test_show_token_with_no_token_shows_nothing(app: Flask) -> None:
    client = _admin(app)
    assert client.post("/settings/system/mcp/show").status_code == 302
    html = client.get("/agent").get_data(as_text=True)
    assert "TESSERAE_MCP_TOKEN=&lt;your-token&gt;" in html
    assert "Create a token" in html


def test_show_token_needs_the_admin_session(app: Flask) -> None:
    _admin(app).post("/settings/system/mcp/regenerate")
    token = _app_section(app)["mcp_token_secret"]
    stranger = app.test_client()
    stranger.post("/settings/system/mcp/show")
    assert token not in stranger.get("/agent", follow_redirects=True).get_data(as_text=True)


def test_a_new_token_after_show_reads_as_new(app: Flask) -> None:
    client = _admin(app)
    client.post("/settings/system/mcp/regenerate")
    client.post("/settings/system/mcp/show")
    client.post("/settings/system/mcp/regenerate")
    token = _app_section(app)["mcp_token_secret"]
    html = client.get("/agent").get_data(as_text=True)
    assert f"TESSERAE_MCP_TOKEN={token}" in html
    assert "A new token is in the text below" in html


def test_token_form_returns_to_the_page_it_was_on(app: Flask) -> None:
    client = _admin(app)

    resp = client.post(
        "/settings/system/mcp/regenerate",
        data={"next": "/agent?connect=1"},
        follow_redirects=False,
    )
    assert resp.location.endswith("/agent?connect=1")

    # Only a path on this server is followed.
    resp = client.post(
        "/settings/system/mcp/regenerate",
        data={"next": "//evil.example/agent"},
        follow_redirects=False,
    )
    assert resp.location.endswith("/agent")


def test_same_computer_uses_loopback_and_no_token(app: Flask) -> None:
    html = _admin(app).get("/agent?where=same").get_data(as_text=True)

    assert "TESSERAE_URL=http://127.0.0.1" in html
    assert "TESSERAE_MCP_TOKEN" not in html
    assert "Create a token" not in html.split("Access")[0]


def test_switched_off_page_offers_to_turn_it_on(app: Flask) -> None:
    client = _admin(app)
    client.post("/settings/system/mcp/toggle", data={"enable": "0"})

    html = client.get("/agent").get_data(as_text=True)
    assert "Agent access is switched off" in html
    assert "Turn on agent access" in html
    assert "claude mcp add" not in html

    client.post("/settings/system/mcp/toggle", data={"enable": "1"})
    assert "claude mcp add" in client.get("/agent").get_data(as_text=True)


# -- the page, connected ------------------------------------------------


def test_page_turns_over_once_an_agent_has_called(app: Flask) -> None:
    client = _admin(app)
    before = client.get("/agent/status.json").get_json()
    assert before["seen"] is False

    client.get("/api/mcp/devices", headers=BRIDGE)

    after = client.get("/agent/status.json").get_json()
    assert after["seen"] is True
    assert after["state"] != before["state"]

    html = client.get("/agent").get_data(as_text=True)
    assert "Things to ask for" in html
    assert "Built by your agent" in html
    assert "Waiting for your agent to connect" not in html
    assert "tesserae-mcp 0.25.0" in html
    assert f'data-state="{after["state"]}"' in html


def test_connect_steps_are_still_reachable_when_connected(app: Flask) -> None:
    client = _admin(app)
    client.get("/api/mcp/devices", headers=BRIDGE)

    html = client.get("/agent?connect=1").get_data(as_text=True)

    assert "claude mcp add" in html
    assert "An agent has connected to this server" in html
    # The steps' own links keep the page on the connect view.
    assert "?agent=codex&connect=1" in html.replace("&amp;", "&")


def test_dashboards_an_agent_made_are_listed(app: Flask) -> None:
    client = _admin(app)
    made = client.post(
        "/api/mcp/pages", json={"name": "Kitchen morning", "w": 800, "h": 480}, headers=BRIDGE
    )
    assert made.status_code in (200, 201), made.get_data(as_text=True)

    html = client.get("/agent").get_data(as_text=True)
    assert "Kitchen morning" in html
    assert client.get("/agent/status.json").get_json()["pages"] == 1
    # And a prompt is written about it.
    assert "Look at my Kitchen morning dashboard" in html


def test_a_run_in_flight_is_named(app: Flask) -> None:
    client = _admin(app)
    made = client.post(
        "/api/mcp/pages", json={"name": "Hallway board", "w": 800, "h": 480}, headers=BRIDGE
    )
    page_id = made.get_json()["id"]
    client.get(f"/api/mcp/pages/{page_id}", headers=BRIDGE)

    assert client.get("/agent/status.json").get_json()["working"] is True
    html = client.get("/agent").get_data(as_text=True)
    assert "Working now" in html
    assert "Hallway board" in html


# -- the setup wizard ---------------------------------------------------


def test_wizard_offers_an_agent_for_the_first_dashboard(app: Flask) -> None:
    client = _admin(app)

    choice = client.get("/onboarding/dashboard").get_data(as_text=True)
    assert "Ask an agent to build it" in choice
    assert "Create a starter dashboard" in choice
    assert "/onboarding/dashboard?via=agent" in choice

    steps = client.get("/onboarding/dashboard?via=agent").get_data(as_text=True)
    assert "claude mcp add" in steps
    assert "Waiting for your agent to connect" in steps
    assert "agent-page.js" in steps


def test_wizard_token_comes_back_to_the_wizard(app: Flask) -> None:
    client = _admin(app)
    page = client.get("/onboarding/dashboard?via=agent").get_data(as_text=True)
    assert 'name="next" value="/onboarding/dashboard?via=agent"' in page

    resp = client.post(
        "/settings/system/mcp/regenerate",
        data={"next": "/onboarding/dashboard?via=agent"},
        follow_redirects=True,
    )
    token = _app_section(app)["mcp_token_secret"]
    assert f"TESSERAE_MCP_TOKEN={token}" in resp.get_data(as_text=True)
