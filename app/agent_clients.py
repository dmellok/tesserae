"""How each common AI agent is told about the Tesserae MCP bridge.

The Agent page (:mod:`app.agent_page`) and the last step of the setup wizard
show one of these per agent: a heading that says where the text goes, the
text itself with this server's address already in it, and a line of help.
Every agent launches the same thing, ``tesserae-mcp`` with two environment
variables; what differs is only where each one keeps that fact, a command of
its own or a file in its own shape.

The picker is by agent, the program a person types into, and never by model.
Someone running DeepSeek, Qwen or a local model does so through one of these
agents, and connects the one they use.

Pure functions, no Flask: ``snippets(url, token)`` is all the callers need.

mypy --strict applies to this module, see pyproject.toml.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

INSTALL_COMMAND = "pipx install tesserae-mcp"

# What a snippet carries where the token goes while the real one is not on
# hand: the stored token is on the page only when it is made or asked for.
TOKEN_PLACEHOLDER = "<your-token>"

_SERVER_NAME = "tesserae"
_COMMAND = "tesserae-mcp"
_URL_VAR = "TESSERAE_URL"
_TOKEN_VAR = "TESSERAE_MCP_TOKEN"


@dataclass(frozen=True)
class Snippet:
    """One agent's instructions, ready to show."""

    key: str
    label: str
    heading: str
    code: str
    hint: str


def _env(url: str, token: str | None) -> dict[str, str]:
    env = {_URL_VAR: url}
    if token:
        env[_TOKEN_VAR] = token
    return env


def _cli(head: str, flag: str, env: dict[str, str]) -> str:
    """A shell command over several lines: the install, then the agent's own
    ``mcp add`` with one ``flag KEY=value`` per variable."""
    lines = [head]
    lines += [f"  {flag} {key}={value}" for key, value in env.items()]
    lines.append(f"  -- {_COMMAND}")
    return INSTALL_COMMAND + "\n" + " \\\n".join(lines)


def _mcp_servers(env: dict[str, str]) -> str:
    """The ``mcpServers`` shape Claude Desktop set, which most agents took up."""
    return json.dumps(
        {"mcpServers": {_SERVER_NAME: {"command": _COMMAND, "env": env}}},
        indent=2,
    )


def _vscode(env: dict[str, str]) -> str:
    return json.dumps(
        {"servers": {_SERVER_NAME: {"type": "stdio", "command": _COMMAND, "env": env}}},
        indent=2,
    )


def _opencode(env: dict[str, str]) -> str:
    return json.dumps(
        {"mcp": {_SERVER_NAME: {"type": "local", "command": [_COMMAND], "environment": env}}},
        indent=2,
    )


def _plain(env: dict[str, str]) -> str:
    rows = [INSTALL_COMMAND, "", f"command   {_COMMAND}"]
    rows += [f"env       {key}={value}" for key, value in env.items()]
    return "\n".join(rows)


_INSTALL_FIRST = f"Install the bridge first with {INSTALL_COMMAND}."


def snippets(url: str, token: str | None) -> list[Snippet]:
    """Every agent's instructions for a server at ``url``.

    ``token`` is the text to put where the token goes: the real one, the
    placeholder, or ``None`` for an agent on the same computer as Tesserae,
    which needs no token and gets no token line at all.
    """
    env = _env(url.rstrip("/"), token)
    return [
        Snippet(
            "claude-code",
            "Claude Code",
            "Run this in a terminal",
            _cli(f"claude mcp add {_SERVER_NAME}", "-e", env),
            "Run it on the computer where Claude Code runs. Inside Claude Code, "
            "/mcp shows the Tesserae tools.",
        ),
        Snippet(
            "claude-desktop",
            "Claude Desktop",
            "Add this to claude_desktop_config.json",
            _mcp_servers(env),
            f"{_INSTALL_FIRST} Open the file from Claude Desktop's Settings, "
            "Developer, Edit Config, then restart Claude.",
        ),
        Snippet(
            "codex",
            "Codex",
            "Run this in a terminal",
            _cli(f"codex mcp add {_SERVER_NAME}", "--env", env),
            "Codex keeps this in ~/.codex/config.toml under "
            "[mcp_servers.tesserae]. Check it with codex mcp list.",
        ),
        Snippet(
            "gemini-cli",
            "Gemini CLI",
            "Add this to ~/.gemini/settings.json",
            _mcp_servers(env),
            f"{_INSTALL_FIRST} Inside Gemini CLI, /mcp lists the Tesserae tools "
            "once it has loaded.",
        ),
        Snippet(
            "kimi-code",
            "Kimi Code",
            "Run this in a terminal",
            _cli(f"kimi mcp add --transport stdio {_SERVER_NAME}", "-e", env),
            "Kimi Code keeps this in ~/.kimi-code/mcp.json. Older Kimi CLI "
            "builds read ~/.kimi/mcp.json instead.",
        ),
        Snippet(
            "cursor",
            "Cursor",
            "Add this to ~/.cursor/mcp.json",
            _mcp_servers(env),
            f"{_INSTALL_FIRST} Then reload Cursor.",
        ),
        Snippet(
            "vscode",
            "VS Code",
            "Add this to .vscode/mcp.json",
            _vscode(env),
            f"For GitHub Copilot in agent mode. {_INSTALL_FIRST}",
        ),
        Snippet(
            "windsurf",
            "Windsurf",
            "Add this to ~/.codeium/windsurf/mcp_config.json",
            _mcp_servers(env),
            f"{_INSTALL_FIRST} Then refresh the server list in Windsurf.",
        ),
        Snippet(
            "opencode",
            "OpenCode",
            "Add this to opencode.json",
            _opencode(env),
            f"{_INSTALL_FIRST} The file goes in your project folder or in ~/.config/opencode/.",
        ),
        Snippet(
            "other",
            "Other",
            "Point any MCP client at the bridge",
            _plain(env),
            "The bridge speaks MCP over stdio. Any client that can start a "
            "command with environment variables works.",
        ),
    ]
