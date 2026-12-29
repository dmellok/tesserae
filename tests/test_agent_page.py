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

from app import agent_clients, mcp_tokens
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


def _tokens(app: Flask) -> list[mcp_tokens.Token]:
    return mcp_tokens.list_tokens(app.config["SETTINGS_STORE"])


def _token(app: Flask) -> str:
    """The oldest token's value, or "" when there is none."""
    found = _tokens(app)
    return found[0].token if found else ""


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
    token = _token(app)
    assert token

    first = client.get("/agent").get_data(as_text=True)
    assert f"TESSERAE_MCP_TOKEN={token}" in first
    assert "A new token, <strong>First token</strong>, is in the text below" in first

    second = client.get("/agent").get_data(as_text=True)
    assert token not in second
    assert "TESSERAE_MCP_TOKEN=&lt;your-token&gt;" in second
    assert "Show token" in second
    assert "Add a token for this computer" in second


def test_show_token_writes_the_same_token_in_for_one_load(app: Flask) -> None:
    client = _admin(app)
    client.post("/settings/system/mcp/regenerate")
    token = _token(app)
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
    assert _token(app) == token

    shown = client.get("/agent?connect=1").get_data(as_text=True)
    assert f"TESSERAE_MCP_TOKEN={token}" in shown
    assert "The token <strong>First token</strong> is in the text below" in shown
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
    token = _token(app)
    stranger = app.test_client()
    stranger.post("/settings/system/mcp/show")
    assert token not in stranger.get("/agent", follow_redirects=True).get_data(as_text=True)


def test_a_new_token_after_show_reads_as_new(app: Flask) -> None:
    client = _admin(app)
    client.post("/settings/system/mcp/regenerate")
    client.post("/settings/system/mcp/show")
    client.post("/settings/system/mcp/regenerate")
    token = _token(app)
    html = client.get("/agent").get_data(as_text=True)
    assert f"TESSERAE_MCP_TOKEN={token}" in html
    assert "A new token, <strong>First token</strong>, is in the text below" in html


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


# -- a token for each computer ------------------------------------------


def _add(client: Any, name: str, **form: str) -> None:
    resp = client.post("/settings/system/mcp/add", data={"name": name, **form})
    assert resp.status_code == 302


def _remote_ok(app: Flask, token: str) -> bool:
    resp = app.test_client().get(
        "/api/mcp/catalog",
        headers={"Authorization": f"Bearer {token}"},
        environ_overrides={"REMOTE_ADDR": "203.0.113.9"},
    )
    return bool(resp.status_code == 200)


def test_the_single_token_from_before_is_the_first_token(app: Flask) -> None:
    # An install from before: only the old key, as an upgrade finds it.
    app.config["SETTINGS_STORE"].patch_section("app", {"mcp_token_secret": "old-token"})
    client = _admin(app)

    html = client.get("/agent").get_data(as_text=True)
    assert "First token" in html
    assert "Made in an earlier version" in html
    assert "old-token" not in html
    # Reading the page changed nothing on disk.
    assert _app_section(app)["mcp_token_secret"] == "old-token"
    assert "mcp_tokens" not in _app_section(app)
    assert _remote_ok(app, "old-token")

    # Adding one for a second computer leaves the first working.
    _add(client, "Laptop")
    assert [t.name for t in _tokens(app)] == ["First token", "Laptop"]
    assert _tokens(app)[0].token == "old-token"
    assert _app_section(app)["mcp_token_secret"] == ""
    assert _remote_ok(app, "old-token")
    assert _remote_ok(app, _tokens(app)[1].token)


def test_add_a_token_shows_the_new_one_and_keeps_the_others(app: Flask) -> None:
    client = _admin(app)
    client.post("/settings/system/mcp/regenerate")
    client.get("/agent")
    first = _token(app)

    resp = client.post(
        "/settings/system/mcp/add",
        data={"name": "  Work\tMac  ", "next": "/agent?connect=1"},
        follow_redirects=False,
    )
    assert resp.location.endswith("/agent?connect=1")
    assert "token" not in resp.location.split("?", 1)[1].replace("connect", "")
    laptop = _tokens(app)[1]
    assert laptop.name == "Work Mac"
    assert _token(app) == first

    shown = client.get("/agent?connect=1").get_data(as_text=True)
    assert f"TESSERAE_MCP_TOKEN={laptop.token}" in shown
    assert "A new token, <strong>Work Mac</strong>, is in the text below" in shown
    assert first not in shown
    after = client.get("/agent?connect=1").get_data(as_text=True)
    assert laptop.token not in after
    assert "2 tokens exist" in after


def test_show_reveals_the_token_asked_for_and_only_once(app: Flask) -> None:
    client = _admin(app)
    client.post("/settings/system/mcp/regenerate")
    _add(client, "Laptop")
    _add(client, "Work Mac")
    client.get("/agent")
    first, laptop, work = _tokens(app)

    client.post("/settings/system/mcp/show", data={"token": laptop.id})
    shown = client.get("/agent?connect=1").get_data(as_text=True)
    assert f"TESSERAE_MCP_TOKEN={laptop.token}" in shown
    assert "The token <strong>Laptop</strong> is in the text below" in shown
    assert first.token not in shown
    assert work.token not in shown

    after = client.get("/agent?connect=1").get_data(as_text=True)
    for token in (first, laptop, work):
        assert token.token not in after


def test_show_with_several_tokens_and_none_named_shows_nothing(app: Flask) -> None:
    client = _admin(app)
    client.post("/settings/system/mcp/regenerate")
    _add(client, "Laptop")
    client.get("/agent")

    client.post("/settings/system/mcp/show")
    client.post("/settings/system/mcp/show", data={"token": "no-such-id"})
    html = client.get("/agent").get_data(as_text=True)
    for token in _tokens(app):
        assert token.token not in html


def test_the_session_cookie_never_carries_a_token(app: Flask) -> None:
    client = _admin(app)
    client.post("/settings/system/mcp/regenerate")
    with client.session_transaction() as sess:
        held = dict(sess)
    token = _tokens(app)[0]
    assert held["_mcp_token_reveal"] == token.id
    assert token.token not in json.dumps(held, default=str)


def test_revoking_one_token_leaves_the_other_working(app: Flask) -> None:
    client = _admin(app)
    client.post("/settings/system/mcp/regenerate")
    _add(client, "Laptop")
    first, laptop = _tokens(app)
    assert _remote_ok(app, first.token) and _remote_ok(app, laptop.token)

    resp = client.post(
        "/settings/system/mcp/revoke", data={"token": first.id}, follow_redirects=True
    )
    page = resp.get_data(as_text=True)
    assert "The token First token is revoked" in page
    assert first.token not in page and laptop.token not in page
    assert [t.id for t in _tokens(app)] == [laptop.id]
    assert not _remote_ok(app, first.token)
    assert _remote_ok(app, laptop.token)

    # An id that is not there changes nothing.
    client.post("/settings/system/mcp/revoke", data={"token": "no-such-id"})
    client.post("/settings/system/mcp/revoke")
    assert [t.id for t in _tokens(app)] == [laptop.id]


def test_rename_changes_the_name_and_not_the_token(app: Flask) -> None:
    client = _admin(app)
    client.post("/settings/system/mcp/regenerate")
    _add(client, "Laptop")
    laptop = _tokens(app)[1]

    client.post("/settings/system/mcp/rename", data={"token": laptop.id, "name": "Old laptop"})
    assert _tokens(app)[1].name == "Old laptop"
    assert _tokens(app)[1].token == laptop.token
    # An empty name, or one another token has, does not make two alike.
    client.post("/settings/system/mcp/rename", data={"token": laptop.id, "name": "   "})
    assert _tokens(app)[1].name == "Old laptop"
    client.post("/settings/system/mcp/rename", data={"token": laptop.id, "name": "first token"})
    assert _tokens(app)[1].name == "first token 2"
    assert _remote_ok(app, laptop.token)


def test_the_old_regenerate_address_replaces_the_only_or_the_named_token(app: Flask) -> None:
    client = _admin(app)
    client.post("/settings/system/mcp/regenerate")
    first = _tokens(app)[0]

    # One token and no name in the form: it is replaced, as it always was.
    client.post("/settings/system/mcp/regenerate")
    replaced = _tokens(app)[0]
    assert (replaced.id, replaced.name) == (first.id, first.name)
    assert replaced.token != first.token
    assert not _remote_ok(app, first.token)

    # Several and none named: nothing changes.
    _add(client, "Laptop")
    before = _tokens(app)
    client.post("/settings/system/mcp/regenerate")
    assert _tokens(app) == before

    # Several and one named: that one alone.
    client.post("/settings/system/mcp/regenerate", data={"token": before[1].id})
    after = _tokens(app)
    assert after[0] == before[0]
    assert after[1].token != before[1].token
    assert after[1].name == "Laptop"


def test_clear_revokes_every_token(app: Flask) -> None:
    app.config["SETTINGS_STORE"].patch_section("app", {"mcp_token_secret": "old-token"})
    client = _admin(app)
    _add(client, "Laptop")
    laptop = _tokens(app)[1]

    client.post("/settings/system/mcp/clear")
    assert _tokens(app) == []
    assert _app_section(app)["mcp_token_secret"] == ""
    assert not _remote_ok(app, "old-token")
    assert not _remote_ok(app, laptop.token)
    assert "Create a token" in client.get("/agent").get_data(as_text=True)


@pytest.mark.parametrize("action", ["add", "show", "rename", "revoke", "regenerate", "clear"])
def test_token_routes_need_the_admin_session(app: Flask, action: str) -> None:
    client = _admin(app)
    client.post("/settings/system/mcp/regenerate")
    _add(client, "Laptop")
    before = _tokens(app)

    stranger = app.test_client()
    resp = stranger.post(
        f"/settings/system/mcp/{action}",
        data={"token": before[0].id, "name": "Mine"},
        follow_redirects=True,
    )
    body = resp.get_data(as_text=True)
    assert _tokens(app) == before
    for token in before:
        assert token.token not in body
    page = stranger.get("/agent?connect=1", follow_redirects=True).get_data(as_text=True)
    for token in before:
        assert token.token not in page


def test_the_page_lists_tokens_without_their_values(app: Flask) -> None:
    client = _admin(app)
    client.post("/settings/system/mcp/regenerate")
    _add(client, "Laptop")
    _add(client, "<b>Shed</b>")
    client.get("/agent")  # uses up the reveal

    html = client.get("/agent").get_data(as_text=True)
    assert "Laptop" in html and "Not used yet" in html
    assert "&lt;b&gt;Shed&lt;/b&gt;" in html and "<b>Shed</b>" not in html
    assert "Revoke the token Laptop?" in html
    assert "Revoke all 3 tokens?" in html
    for token in _tokens(app):
        assert token.token not in html
    status = client.get("/agent/status.json").get_data(as_text=True)
    for token in _tokens(app):
        assert token.token not in status


def test_wizard_keeps_its_return_path_on_every_token_form(app: Flask) -> None:
    client = _admin(app)
    client.post("/settings/system/mcp/regenerate")
    _add(client, "Laptop")
    client.get("/agent")
    page = client.get("/onboarding/dashboard?via=agent").get_data(as_text=True)
    # The show form and the add form both come back to the wizard.
    assert page.count('name="next" value="/onboarding/dashboard?via=agent"') >= 2
    assert 'value="/agent' not in page

    resp = client.post(
        "/settings/system/mcp/show",
        data={"token": _tokens(app)[1].id, "next": "/onboarding/dashboard?via=agent"},
        follow_redirects=True,
    )
    assert f"TESSERAE_MCP_TOKEN={_tokens(app)[1].token}" in resp.get_data(as_text=True)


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
    token = _token(app)
    assert f"TESSERAE_MCP_TOKEN={token}" in resp.get_data(as_text=True)


def test_companion_wizard_preserves_mcp_flow_and_requires_admin(app: Flask) -> None:
    admin = _admin(app)
    guest = app.test_client()
    assert b"ada-launch" not in guest.get("/login").data
    for endpoint in ("chat", "options", "canvas/preview", "canvas/create"):
        url = "/agent/ada/" + endpoint
        assert guest.post(url, json={}).status_code in (302, 401, 403)
        assert (
            admin.post(url, json={}, headers={"Origin": "https://elsewhere.test"}).status_code
            == 403
        )
    path = "/onboarding/agent?connect=1"
    assert 'name="next" value="' + path + '"' in admin.get(path).get_data(as_text=True)
    res = admin.post("/settings/system/mcp/regenerate", data={"next": path}, follow_redirects=True)
    assert res.request.path == "/onboarding/agent"
    assert _token(app) and _token(app) in res.get_data(as_text=True)
    assert _token(app) not in admin.get(path).get_data(as_text=True)
