"""Tess's operator-configured local Chat Completions provider."""

from __future__ import annotations

import http.client
import json
import secrets
import threading
import urllib.parse
from contextlib import closing
from typing import Any

from flask import current_app

from app import net_guard, tess_brief
from app.state.settings_store import SECRET_MASK
from app.tess_draft import DraftError

_FIELDS = [
    {"name": "url"},
    {"name": "models"},
    {"name": "connection_id"},
    {"name": "key", "secret": True},
]
_MAX_BYTES = 1_000_000
_CONFIG_LOCK = threading.Lock()


def _base(value: str) -> str:
    try:
        if not value or len(value) > 512 or any(c.isspace() or ord(c) < 32 for c in value):
            raise ValueError
        parts = urllib.parse.urlsplit(value)
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.port == 0
            or parts.username is not None
            or parts.query
            or parts.fragment
            or parts.path.rstrip("/") not in ("", "/v1")
            or any(c in value for c in "\\%?#")
        ):
            raise ValueError
        return net_guard.canonical_url(value).rstrip("/").removesuffix("/v1") + "/v1"
    except ValueError:
        raise DraftError(
            "Enter a local HTTP or HTTPS server address, optionally ending in /v1."
        ) from None


def _request(url: str, key: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Only fixed endpoints. Recheck DNS on every request, including tool turns."""
    parts = urllib.parse.urlsplit(_base(url))
    tls = parts.scheme == "https"
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    try:
        with closing(
            net_guard.local_connection(
                parts.hostname or "",
                parts.port or (443 if tls else 80),
                tls=tls,
                timeout=90 if payload else 10,
            )
        ) as conn:
            if payload is None:
                conn.request("GET", "/v1/models", headers=headers)
            else:
                conn.request("POST", "/v1/chat/completions", json.dumps(payload).encode(), headers)
            with conn.getresponse() as response:
                status = response.status
                if status in (401, 403):
                    raise DraftError("The local server denied access. Check its API key.")
                if 300 <= status < 400:
                    raise DraftError("The local server redirected Tess. Enter its final address.")
                if status == 404:
                    raise DraftError("Check the local server’s /v1 API and installed models.")
                if status >= 400:
                    hint = (
                        "tool calling" if payload and "tools" in payload else "structured replies"
                    )
                    if payload and status in (400, 422):
                        raise DraftError(
                            f"Local request rejected (HTTP {status}). Check model support for {hint} and the context size."
                        )
                    raise DraftError(f"Local server error (HTTP {status}). Check the model server.")
                raw = response.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise DraftError("The local reply was too large. Ask for a shorter response.")
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("error"):
            raise DraftError("The local server returned an invalid reply. Check the model server.")
        return data
    except DraftError:
        raise
    except net_guard.BlockedURLError:
        raise DraftError(
            "Use a hostname that resolves to loopback or a private LAN address from Tesserae."
        ) from None
    except TimeoutError:
        raise DraftError(
            "The local model timed out. Check that it is loaded or try a smaller model."
        ) from None
    except (OSError, http.client.HTTPException):
        raise DraftError(
            "Tesserae couldn’t reach the local server. Check its address and port from the Tesserae host."
        ) from None
    except ValueError:
        raise DraftError("The local server did not return valid JSON. Check its /v1 API.") from None


def _settings() -> dict[str, Any]:
    store = current_app.config["SETTINGS_STORE"]
    return dict(store.get_for_runtime("app", "tess_local", _FIELDS))


def options() -> dict[str, Any]:
    config = _settings()
    return {
        "saved": bool(config.get("url")),
        "url": config.get("url", ""),
        "models": {model: model for model in config.get("models", [])},
        "connection_id": config.get("connection_id", ""),
        "has_key": bool(config.get("key")),
    }


def configure(body: dict[str, Any]) -> None:
    """Replace the whole connection only after successful discovery."""
    config: dict[str, Any] = {"url": "", "key": "", "models": [], "connection_id": ""}
    refresh = body.get("refresh") is True
    disconnect = body.get("disconnect") is True
    connection_id = body.get("connection_id", "")
    if not disconnect:
        if refresh:
            saved = check(connection_id)
            url, key = saved["url"], saved["key"]
        else:
            url, key = body.get("url"), body.get("key", "")
        if not isinstance(url, str) or not isinstance(key, str):
            raise DraftError("Check the local address and API key.")
        url = _base(url.strip())
        if key == SECRET_MASK or len(key) > 512 or any(not 33 <= ord(c) <= 126 for c in key):
            raise DraftError("Check the local API key.")
        data = _request(url, key).get("data")
        if not isinstance(data, list):
            raise DraftError("Expected a model list from /v1/models.")
        models = [
            item["id"]
            for item in data
            if isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and 0 < len(item["id"]) <= 160
            and item["id"].isprintable()
            and item["id"].strip()
            and not item["id"].endswith((":cloud", "-cloud"))
        ]
        if not models:
            raise DraftError("No local models found. Install a chat model and connect again.")
        config = {
            "url": url,
            "key": key,
            "models": list(dict.fromkeys(models))[:256],
            "connection_id": connection_id if refresh else secrets.token_urlsafe(18),
        }
    with _CONFIG_LOCK:
        if refresh or disconnect:
            check(connection_id)
        current_app.config["SETTINGS_STORE"].update_for_namespace(
            "app", "tess_local", config, _FIELDS
        )


def check(connection_id: str) -> dict[str, Any]:
    config = _settings()
    if not connection_id or config.get("connection_id") != connection_id:
        raise DraftError(
            "Local server settings changed. Reopen Tess settings and start a new chat."
        )
    return config


def completion(
    connection_id: str,
    model: str,
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
    schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    config = check(connection_id)
    if model not in config["models"]:
        raise DraftError("Choose an installed local model in Tess settings.")
    payload: dict[str, Any] = {"messages": messages, "model": model, "stream": False}
    if tools:
        payload["tools"] = [{"type": "function", "function": tool} for tool in tools]
    if schema:
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "tess_reply", "schema": schema, "strict": True},
        }
    result = _request(config["url"], config["key"], payload)
    try:
        choice = result["choices"][0]
        if choice.get("finish_reason") == "length":
            raise DraftError(
                "The local model ran out of room. Increase its context or shorten the chat."
            )
        message = choice["message"]
        if not isinstance(message, dict) or message.get("role") != "assistant":
            raise TypeError
        return message
    except (KeyError, TypeError, AttributeError, IndexError):
        raise DraftError("Expected a Chat Completions reply from the local server.") from None


def draft(
    connection_id: str,
    model: str,
    instructions: str,
    context: str,
    images: list[str],
    schema: dict[str, Any],
) -> dict[str, Any]:
    message = completion(
        connection_id,
        model,
        [
            {"role": "system", "content": instructions},
            {"role": "user", "content": tess_brief.content("local_model", context, images)},
        ],
        schema=schema,
    )
    try:
        result = json.loads(message["content"])
        if not isinstance(result, dict):
            raise TypeError
        return result
    except (KeyError, ValueError, TypeError):
        raise DraftError("Choose a local model that supports structured JSON replies.") from None
