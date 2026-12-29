"""Tess's in-process transport for the same tools the stdio bridge registers."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import inspect
import io
import json
import re
import secrets
import sys
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, get_type_hints

from flask import current_app, session
from PIL import Image
from pydantic import BaseModel, ConfigDict, ValidationError, create_model
from werkzeug.wrappers import Request, Response

from app import experiments, mcp_docs, mcp_tokens, tess_draft, tess_local

GRANT = "tess_mcp"
# New tools require review unless explicitly classified here.
READS = frozenset(
    {
        "list_widgets",
        "list_fonts",
        "list_icons",
        "list_services",
        "get_widget_options",
        "get_widget_choices",
        "probe_widget_data",
        "list_devices",
        "list_pages",
        "get_canvas",
        "arrange",
        "measure_text",
        "describe_actions",
        "render_report",
        "render_preview",
        "list_rotations",
        "list_schedules",
        "list_decks",
        "suggest_decks",
        "native_scene_guide",
        "get_native_scene",
        "render_native_preview",
    }
)


def access() -> dict[str, Any]:
    if not experiments.is_enabled("mcp"):
        return {"enabled": False}
    tokens = mcp_tokens.list_tokens(current_app.config["SETTINGS_STORE"])
    grant = session.get(GRANT, {})
    if (
        grant.get("provider") == "local_model"
        and grant.get("connection_id") != tess_local.options()["connection_id"]
    ):
        session.pop(GRANT, None)
        grant = {}
    active = next(
        (t for t in tokens if t.id == grant.get("id") and _version(t) == grant.get("version")), None
    )
    return {
        "enabled": True,
        "tokens": {t.id: t.name for t in tokens},
        "active": active.id if active else "",
        "provider": grant["provider"] if active else "",
    }


def _version(token: mcp_tokens.Token) -> str:
    return hashlib.sha256(token.token.encode()).hexdigest()


def grant(provider: str, token_id: str, *, connection_id: str = "") -> None:
    if not token_id:
        session.pop(GRANT, None)
        return
    if not experiments.is_enabled("mcp") or provider not in ("openai", "anthropic", "local_model"):
        raise tess_draft.DraftError(
            "Enable MCP and select OpenAI, Anthropic or a local model first."
        )
    if provider == "local_model":
        tess_local.check(connection_id)
    settings = current_app.config["SETTINGS_STORE"]
    token: mcp_tokens.Token | None
    if token_id == "new":
        try:
            token = mcp_tokens.add_token(settings, "Tess")
        except mcp_tokens.TooManyTokensError:
            raise tess_draft.DraftError(
                "Choose an existing MCP token or revoke one on the Agent page."
            ) from None
    else:
        token = mcp_tokens.get_token(settings, token_id)
    if not token:
        raise tess_draft.DraftError("Choose an available MCP token.")
    session[GRANT] = {
        "provider": provider,
        "connection_id": connection_id if provider == "local_model" else "",
        "id": token.id,
        "version": _version(token),
        "nonce": secrets.token_urlsafe(24),
    }


def _token(provider: str) -> mcp_tokens.Token:
    grant = session.get(GRANT, {})
    if not experiments.is_enabled("mcp") or provider != grant.get("provider"):
        raise tess_draft.DraftError("MCP access is off for this provider. Check Tess’s settings.")
    if provider == "local_model":
        tess_local.check(grant.get("connection_id", ""))
    token = mcp_tokens.get_token(current_app.config["SETTINGS_STORE"], grant["id"])
    if not token or _version(token) != grant["version"]:
        raise tess_draft.DraftError("MCP access changed. Choose a token again in Tess’s settings.")
    return token


def require(provider: str) -> str:
    _token(provider)
    return str(session[GRANT]["nonce"])


def _open(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, bytes, Any]:
    """Dispatch only bridge-built paths through Flask's normal MCP gate and hooks."""
    token = _token(session[GRANT]["provider"])
    if not path.startswith("/") or ".." in path.split("?")[0].split("/"):
        raise tess_draft.DraftError("Invalid MCP path.")
    inner = Request.from_values(
        path="/api/mcp" + path,
        method=method,
        json=body,
        headers={"Authorization": "Bearer " + token.token, "User-Agent": "Tess"},
        # No loopback address or browser credentials. Only the selected MCP
        # token can authorise this call, including on a loopback server.
        environ_overrides={"REMOTE_ADDR": ""},
    )
    with Response.from_app(current_app, inner.environ) as response:
        if response.status_code in (401, 403):
            raise tess_draft.DraftError(
                "MCP denied this action. Check your token and server settings."
            )
        return response.status_code, response.get_data(), response.headers


def _request(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, bytes, str]:
    status, raw, headers = _open(method, path, body)
    return status, raw, headers.get("Content-Type", "")


def _json(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    status, raw, _ = _request(method, path, body)
    try:
        result = json.loads(raw) if raw else {}
    except ValueError:
        result = {"error": "No JSON response from the MCP endpoint."}
    if status >= 400 and isinstance(result, dict):
        result["_status"] = status
    return result


@dataclass
class Preview:
    data: bytes
    format: str

    def png(self) -> str:
        # The two providers accept PNG. Use a contact sheet for an animated native preview.
        with Image.open(io.BytesIO(self.data)) as image:
            total = getattr(image, "n_frames", 1)
            frames = min(4, total)
            tile = 1024 if frames == 1 else 480
            rendered = []
            for index in range(frames):
                if frames > 1:
                    image.seek(index * (total - 1) // (frames - 1))
                thumb = image.convert("RGB")
                thumb.thumbnail((tile, tile))
                rendered.append(thumb)
            w, h = rendered[0].size
            sheet = Image.new("RGB", (w * min(frames, 2), h * ((frames + 1) // 2)), "white")
            for index, frame in enumerate(rendered):
                sheet.paste(frame, ((index % 2) * w, (index // 2) * h))
            buf = io.BytesIO()
            sheet.save(buf, format="PNG")
            return base64.b64encode(buf.getvalue()).decode("ascii")


@dataclass(frozen=True)
class Tool:
    fn: Any
    args: type[BaseModel]
    description: str

    def validate(self, values: Any) -> dict[str, Any]:
        try:
            args = self.args.model_validate(values).model_dump(exclude_unset=True)
        except ValidationError:
            raise tess_draft.DraftError(
                "Tess supplied invalid tool arguments. No action was taken."
            ) from None
        # Some bridge functions interpolate IDs into paths. An ID must stay
        # one literal segment, never a query string or a different endpoint.
        for key, value in args.items():
            if (
                (key.endswith("_id") or key in ("widget", "font", "base_rev"))
                and value
                and (value in (".", "..") or re.search(r"[/\\%?#\x00-\x1f]", value))
            ):
                raise tess_draft.DraftError("Invalid MCP identifier.")
        return args


@cache
def registry() -> dict[str, Tool]:
    # Import the bundled version, never an unrelated installed stdio bridge.
    # The console entry point used by Docker need not have the repo on sys.path.
    package = Path(__file__).resolve().parents[1] / "packages/tesserae-mcp/tesserae_mcp/__init__.py"
    spec = importlib.util.spec_from_file_location("_tesserae_chat_bridge", package)
    if not package.is_file() or not spec or not spec.loader:
        raise tess_draft.DraftError("This server is missing the bundled MCP bridge.")
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    tools = {}
    for fn in bridge.tool_functions(sys.modules[__name__], Preview):
        hints = get_type_hints(fn)
        fields: dict[str, Any] = {}
        for key, param in inspect.signature(fn).parameters.items():
            # File shortcuts belong to a local CLI user. Accept inline scenes only.
            if key not in ("save_path", "scene_path"):
                fields[key] = (
                    hints[key],
                    ... if param.default is inspect.Parameter.empty else param.default,
                )
        model = create_model(
            fn.__name__, __config__=ConfigDict(extra="forbid", strict=True), **fields
        )
        description = mcp_docs.TOOL_DOCS[fn.__name__].split("\n\n")[0]
        tools[fn.__name__] = Tool(fn, model, description[:900])
    return tools


def run(name: str, args: dict[str, Any]) -> tuple[str, str]:
    """Return the result and, for visual tools, the actual rendered preview."""
    tool = registry()[name]
    try:
        result = tool.fn(**tool.validate(args))
        image = ""
        if isinstance(result, Preview):
            image = result.png()
            result = {"preview": "attached"}
        elif isinstance(result, list) and result and isinstance(result[0], Preview):
            image = result[0].png()
            result = {"preview": "attached", "notes": result[1:]}
    except (RuntimeError, ValueError, OSError):
        raise tess_draft.DraftError(
            f"{name} could not finish. Check the Agent log before retrying."
        ) from None
    text = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    if len(text) > 160000:
        text = json.dumps(
            {
                "truncated": True,
                "note": "Request a narrower result. Do not overwrite a truncated document.",
                "excerpt": text[:60000],
            }
        )
    return text, image
