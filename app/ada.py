"""Optional Tess chat. The default draft path has no tools. Explicitly
authorised sessions use the MCP bridge in tess_agent instead.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Annotated, Any, Literal

from flask import current_app
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app import openai_images, tess_brief, tess_draft, tess_local
from app.panel import resolve_settings_panel

MODEL = "gpt-4.1-mini"
ASTRA = "gpt-6.3-astra"
OPENAI_MODELS = {
    MODEL: "GPT-4.1 mini",
    "gpt-5.4-mini": "GPT-5.4 mini",
    ASTRA: "GPT-6.3 Astra",
}
ANTHROPIC_MODEL = "claude-haiku-5-5"
KEY_NAMES = {"openai": "api_key", "anthropic": "anthropic_api_key"}
KEY_FIELDS = [{"name": name, "secret": True} for name in KEY_NAMES.values()]
MAX_REPLY = 32_000
FIELDS = {
    "message": "Brief reply. Use Markdown where helpful. Explain what changed or answer the question.",
    "widgets": "Comma-separated available widget keys in display order. Empty string for conversation without a new draft.",
    "layout": "focus or grid",
    "style": "One of " + ", ".join(tess_draft.STYLES),
    "theme": "One of " + ", ".join(tess_draft.THEMES),
}
# For models that don't get the field descriptions from a schema.
FIELD_RULES = "\nReturn only a JSON object with these string fields: " + json.dumps(FIELDS)


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    role: Literal["user", "assistant"]
    text: str = Field(max_length=MAX_REPLY, min_length=1)


class Chat(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    cat: Literal["ada", "tux", "agent"] = "agent"
    provider: str = Field(min_length=1, max_length=160)
    tools: bool = False
    connection_id: str = Field(default="", max_length=64)
    canvas_id: str = Field(default="", pattern=r"^[a-zA-Z0-9_-]{1,128}$")
    model: str = Field(default="", max_length=160)
    prompt: str = Field(min_length=1, max_length=600)
    guide: bool = False
    answers: list[tess_brief.Answer] | None = Field(default=None, max_length=3)
    images: list[Annotated[str, Field(min_length=1, max_length=1_400_000)]] = Field(
        default_factory=list, max_length=3, repr=False
    )
    history: list[Turn] = Field(default_factory=list, max_length=8)
    draft: tess_draft.Draft | None = None


def saved_key(provider: str = "openai") -> str:
    store = current_app.config["SETTINGS_STORE"]
    return str(store.get_for_runtime("app", "ada", KEY_FIELDS).get(KEY_NAMES[provider]) or "")


def _anthropic_request(
    key: str, payload: dict[str, Any] | None = None, *, after_id: str = ""
) -> Any:
    path = "/messages" if payload else "/models?limit=100"
    if after_id:
        path += "&" + urllib.parse.urlencode({"after_id": after_id})
    req = urllib.request.Request(
        "https://api.anthropic.com/v1" + path,
        data=json.dumps(payload).encode() if payload else None,
        headers={"anthropic-version": "2026-10-21", "Content-Type": "application/json"},
    )
    req.add_unredirected_header("Authorization", "Bearer " + key)
    with urllib.request.urlopen(req, timeout=90 if payload else 10) as response:
        return json.loads(response.read(1000000))


def _anthropic_problem(status: int, error: Any) -> str:
    # Provider messages may echo credentials, user input or tool arguments.
    error = error if isinstance(error, dict) else {}
    kind = error.get("type")
    details = error.get("details")
    code = details.get("error_code") if isinstance(details, dict) else None
    if code == "enforced_spend_limit_reached":
        return "Anthropic’s API spending limit was reached. Check your account limits."
    if status == 401 or kind == "authentication_error":
        return "Anthropic rejected the API key. Replace it in Tess’s chat settings."
    if status == 402 or kind == "billing_error":
        return "Anthropic reported a billing problem. Check your API credits and payment details."
    if status == 403 or kind == "permission_error":
        return "Anthropic denied access. Check your workspace permissions and model access."
    if status == 404 or kind == "not_found_error":
        return "Anthropic couldn’t find the requested resource. Check your Claude model selection."
    if status == 413 or kind == "request_too_large":
        return "The request is too large for Claude. Shorten the chat or remove attachments."
    if status == 429 or kind == "rate_limit_error":
        return "Anthropic’s rate limit was reached. Wait before retrying or check your API limits."
    if status in (408, 504) or kind == "timeout_error":
        return "Anthropic timed out. Try a smaller request."
    if status == 529 or kind == "overloaded_error":
        return "Anthropic is overloaded. Try again later."
    if status >= 500 or kind == "api_error":
        return "Anthropic is temporarily unavailable. Try again later."
    if status == 400 or kind == "invalid_request_error":
        return "Anthropic rejected Tess’s request. Try a simpler prompt or another Claude model."
    return "Anthropic couldn’t complete the request."


def claude_request(
    key: str, payload: dict[str, Any] | None = None, *, after_id: str = ""
) -> dict[str, Any]:
    """Translate failures consistently for discovery, Canvas drafts and MCP."""
    try:
        if after_id:
            result = _anthropic_request(key, after_id=after_id)
        elif payload is None:
            result = _anthropic_request(key)
        else:
            result = _anthropic_request(key, payload)
    except urllib.error.HTTPError as exc:
        with exc:
            try:
                error = json.loads(exc.read(65536))["error"]
            except (OSError, ValueError, KeyError, TypeError):
                error = None
        raise tess_draft.DraftError(
            f"{_anthropic_problem(exc.code, error)} (HTTP {exc.code})"
        ) from None
    except OSError as exc:
        if isinstance(getattr(exc, "reason", exc), TimeoutError):
            raise tess_draft.DraftError("Anthropic timed out. Try a smaller request.") from None
        raise tess_draft.DraftError(
            "Tesserae couldn’t reach Anthropic. Check the server’s network connection."
        ) from None
    except ValueError:
        raise tess_draft.DraftError("Anthropic returned an unreadable response.") from None

    if not isinstance(result, dict):
        raise tess_draft.DraftError("Anthropic returned an unreadable response.")
    if result.get("type") == "error" or result.get("error"):
        raise tess_draft.DraftError(_anthropic_problem(0, result.get("error")))
    reason = result.get("stop_reason")
    if reason == "max_tokens":
        raise tess_draft.DraftError("Claude reached its reply limit. Ask for one change at a time.")
    if reason == "model_context_window_exceeded":
        raise tess_draft.DraftError("Claude’s context window is full. Start a new chat.")
    if reason == "refusal":
        raise tess_draft.DraftError("Claude declined this request. Try rephrasing it.")
    if reason == "pause_turn":
        raise tess_draft.DraftError("Claude paused before finishing. Try a smaller request.")
    return result


class ClaudeModel(BaseModel):
    label: str
    structured: bool
    max_tokens: int


def claude_models(key: str, *, refresh: bool = False) -> dict[str, ClaudeModel]:
    """Cache one catalogue per installation, never the raw API key."""
    fingerprint = hashlib.sha256(key.encode()).digest()
    cache = current_app.extensions.get("tess_claude_models")
    if not refresh and cache and cache[0] == fingerprint and cache[1] > time.monotonic():
        return dict(cache[2])
    models: dict[str, ClaudeModel] = {}
    seen: set[str] = set()
    try:
        page = claude_request(key)
        while True:
            for item in page["data"]:
                name = item["id"]
                if not name.startswith("claude-") or item.get("lifecycle") == "retired":
                    continue
                capabilities = item.get("capabilities") or {}
                models[name] = ClaudeModel(
                    label=item.get("display_name") or name,
                    structured=capabilities.get("structured_outputs", {}).get("supported", True),
                    max_tokens=item.get("max_tokens") or 8000,
                )
            if not page.get("has_more"):
                break
            cursor = page["last_id"]
            if not cursor or cursor in seen:
                raise ValueError
            seen.add(cursor)
            page = claude_request(key, after_id=cursor)
        if not models:
            raise ValueError
    except tess_draft.DraftError:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise tess_draft.DraftError(
            "Couldn’t load Claude models. Check the Anthropic key, model access and connection."
        ) from None
    current_app.extensions["tess_claude_models"] = (fingerprint, time.monotonic() + 300, models)
    return models


def claude_access(model: str) -> tuple[str, ClaudeModel]:
    key = saved_key("anthropic")
    if not key:
        raise tess_draft.DraftError("Add an Anthropic API key.")
    info = claude_models(key).get(model)
    if not info:
        raise tess_draft.DraftError("Choose an available Claude model in Tess’s settings.")
    return key, info


def save_key(key: str, provider: str = "openai", *, test_model: str | None = None) -> None:
    if provider not in ("openai", "anthropic"):
        raise tess_draft.DraftError("Choose OpenAI or Anthropic.")
    if key:
        if len(key) > 512 or not key.isascii() or not key.isprintable() or " " in key:
            raise tess_draft.DraftError("Check your API key.")
        if provider == "anthropic":
            if key.startswith("sk-") and not key.startswith("sk-ant-"):
                raise tess_draft.DraftError("Check that this is an Anthropic API key.")
            ok = bool(claude_models(key, refresh=True))
        else:
            if key.startswith("sk-ant-"):
                raise tess_draft.DraftError("Select Anthropic to save a Claude API key.")
            if test_model is not None:
                test_openai(test_model, key)
                ok = True
            else:
                # Older clients do not consent to a billable test.
                ok, _ = openai_images.check_key(key)
        if not ok:
            raise tess_draft.DraftError(
                "Couldn’t verify this key. Check the key, model access and your connection."
            )
    current_app.config["SETTINGS_STORE"].update_for_namespace(
        "app", "ada", {KEY_NAMES[provider]: key}, KEY_FIELDS
    )


def options(*, load_claude: bool = False) -> dict[str, Any]:
    key = saved_key("anthropic")
    claude: dict[str, Any] = {"saved": bool(key), "model": ANTHROPIC_MODEL, "models": {}}
    if load_claude and key:
        try:
            claude["models"] = {k: v.label for k, v in claude_models(key).items()}
        except tess_draft.DraftError as exc:
            # Keep the remove-key control usable even when discovery fails.
            claude["error"] = str(exc)
    return {
        "saved": bool(saved_key()),
        "shared": bool(openai_images.resolve_key()),
        "model": MODEL,
        "models": OPENAI_MODELS,
        "anthropic": claude,
        "local_model": tess_local.options(),
    }


def _reply_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(FIELDS),
        "properties": {k: {"type": "string", "description": v} for k, v in FIELDS.items()},
    }


def _local_schema() -> dict[str, Any]:
    """Local servers can keep schema descriptions from the model, but they enforce an enum."""
    schema = _reply_schema()
    for field, values in {
        "layout": tess_draft.LAYOUTS,
        "style": tess_draft.STYLES,
        "theme": tess_draft.THEMES,
    }.items():
        schema["properties"][field]["enum"] = list(values)
    return schema


def _anthropic(
    instructions: str,
    context: str,
    model: str,
    *,
    images: list[str] | None = None,
    guide: bool = False,
) -> Any:
    key, info = claude_access(model)
    payload: dict[str, Any] = {
        "model": model,
        "max_tokens": min(info.max_tokens, 4096),
        "system": instructions,
        "messages": [
            {"role": "user", "content": tess_brief.content("anthropic", context, images or [])}
        ],
    }
    if info.structured:
        payload["output_config"] = {
            "format": {
                "type": "json_schema",
                "schema": tess_brief.SCHEMA if guide else _reply_schema(),
            }
        }
    elif guide:
        payload["system"] += "\nReturn only JSON matching this schema: " + json.dumps(
            tess_brief.SCHEMA
        )
    else:
        # Older models can return JSON as text. Validate it like a structured reply.
        payload["system"] += FIELD_RULES
    result = claude_request(key, payload)
    try:
        if result["stop_reason"] != "end_turn":
            raise ValueError
        text = next(part["text"] for part in result["content"] if part["type"] == "text")
        if not info.structured:
            text = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```")
        return json.loads(text)
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        raise tess_draft.DraftError(
            "Claude returned an invalid draft. Try a simpler request."
        ) from None


def _openai_problem(status: int, error: Any, model: str) -> str:
    # Only translate known codes. Provider messages can include credentials,
    # prompt fragments or account details and must never be displayed verbatim.
    error = error if isinstance(error, dict) else {}
    code = error.get("code")
    if status == 401 or code == "invalid_api_key":
        return "OpenAI rejected the API key. Replace it in Tess’s chat settings."
    if code == "model_not_found" or status == 404:
        return f"OpenAI couldn’t use {model}. Choose another model or check project access."
    if status == 403 or code == "insufficient_permissions":
        return f"OpenAI denied access. Check that the key can write to Responses and the project can use {model}."
    if code in (
        "organization_spend_limit_exceeded",
        "project_spend_limit_exceeded",
        "api_key_spend_limit_exceeded",
        "organization_usage_limit_exceeded",
    ):
        return "OpenAI reports a spending or usage limit. Check the key, project and organization limits."
    if (
        code in ("insufficient_quota", "credit_balance_exhausted", "billing_hard_limit_reached")
        or error.get("type") == "insufficient_quota"
    ):
        return "OpenAI reports no available API quota. Check the API project’s credits and spending limits."
    if status == 429 or code == "rate_limit_exceeded":
        return "OpenAI’s rate limit was reached. Wait a moment before trying again."
    if status >= 500 or code == "server_error":
        return "OpenAI is temporarily unavailable. Try again later."
    if status == 400:
        return f"OpenAI rejected Tess’s request for {model} (HTTP 400). Try another model."
    return "OpenAI couldn’t complete this response. Try again."


def test_local(connection_id: str, model: str) -> None:
    """Exercise structured replies without reading any dashboard or conversation."""
    result = tess_local.draft(
        connection_id,
        model,
        "Return a short JSON reply. Set message to OK and widgets to an empty string."
        + FIELD_RULES,
        '{"request":"Connection test"}',
        [],
        _local_schema(),
    )
    if (
        not all(isinstance(result.get(field), str) for field in FIELDS)
        or not result["message"].strip()
    ):
        raise tess_draft.DraftError(
            "The local model didn’t return the required draft fields. Try another model."
        )


def test_openai(model: str, key: str | None = None) -> None:
    # Match the real chat endpoint, schema and model without including any
    # conversation, widget inventory, display dimensions or saved draft.
    _openai(
        "Return a short JSON reply. Set message to OK and all other fields to empty strings.",
        '{"request":"Connection test"}',
        model,
        key=key,
    )


def _openai(
    instructions: str,
    context: str,
    model: str,
    *,
    key: str | None = None,
    images: list[str] | None = None,
    guide: bool = False,
) -> Any:
    payload: dict[str, Any] = {
        "model": model,
        "store": False,
        # Reasoning shares the output budget with the structured reply.
        "max_output_tokens": 2048 if model == ASTRA else 700,
        "instructions": instructions,
        "input": [{"role": "user", "content": tess_brief.content("openai", context, images)}]
        if images
        else context,
        "text": {
            "format": {
                "type": "json_schema",
                "name": "design_questions" if guide else "dashboard_reply",
                "strict": True,
                "schema": tess_brief.SCHEMA if guide else _reply_schema(),
            }
        },
    }
    result = openai_request(payload, key=key)
    try:
        for item in result["output"]:
            if item["type"] != "message":
                continue
            for part in item["content"]:
                if part["type"] == "refusal":
                    raise tess_draft.DraftError("OpenAI declined this request. Try rephrasing it.")
                if part["type"] == "output_text":
                    data = json.loads(part["text"])
                    if guide:
                        return data
                    if (
                        not isinstance(data, dict)
                        or not all(isinstance(data.get(k), str) for k in FIELDS)
                        or not data["message"].strip()
                    ):
                        raise ValueError
                    return data
        raise ValueError
    except tess_draft.DraftError:
        raise
    except (ValueError, KeyError, TypeError):
        raise tess_draft.DraftError(
            "OpenAI replied, but Tess couldn’t read the response. Try another model."
        ) from None


def openai_request(payload: dict[str, Any], *, key: str | None = None) -> dict[str, Any]:
    model = payload["model"]
    if not isinstance(model, str) or model not in OPENAI_MODELS:
        raise tess_draft.DraftError("Choose a supported OpenAI model.")
    key = key or saved_key() or openai_images.resolve_key()
    if not key:
        raise tess_draft.DraftError("Add an OpenAI key.")
    if model == ASTRA:
        payload["reasoning"] = {"effort": "low"}
    elif model == "gpt-5.4-mini":
        payload["reasoning"] = {"effort": "none"}
    req = urllib.request.Request(
        openai_images.API_BASE + "/responses",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "tesserae/chat"},
    )
    req.add_unredirected_header("Authorization", "Bearer " + key)
    try:
        with urllib.request.urlopen(req, timeout=90 if model == ASTRA else 45) as response:
            raw = response.read(1000000)
    except urllib.error.HTTPError as exc:
        with exc:
            try:
                error = json.loads(exc.read(65536))["error"]
            except (OSError, ValueError, KeyError, TypeError):
                error = None
        raise tess_draft.DraftError(_openai_problem(exc.code, error, model)) from None
    except TimeoutError:
        raise tess_draft.DraftError("OpenAI timed out. Try again.") from None
    except OSError:
        raise tess_draft.DraftError(
            "Tesserae couldn’t reach OpenAI. Check the server’s network connection."
        ) from None
    try:
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError
        if result.get("error") or result.get("status") == "failed":
            raise tess_draft.DraftError(_openai_problem(0, result.get("error"), model))
        if result.get("status") == "incomplete":
            raise tess_draft.DraftError(
                "OpenAI returned an incomplete reply. Try a shorter request."
            )
        return result
    except tess_draft.DraftError:
        raise
    except ValueError:
        raise tess_draft.DraftError("OpenAI returned an unreadable response.") from None


def _task(task: str, instructions: str, context: str) -> Any:
    ha, tasks = tess_draft.home()
    if task not in tasks:
        raise tess_draft.DraftError("Choose an available AI Task.")
    data = {
        "entity_id": task,
        "task_name": "Tesserae chat",
        "instructions": instructions + "\n" + context,
        "structure": {
            k: {"description": v, "required": True, "selector": {"text": {}}}
            for k, v in FIELDS.items()
        },
    }
    try:
        return ha.call_service_with_response("ai_task", "generate_data", data=data, timeout=60)[
            "service_response"
        ]["data"]
    except Exception:
        raise tess_draft.DraftError("Home Assistant couldn’t answer. Check your AI Task.") from None


# A widget-only preview cannot represent these requests. Offer setup before sending a
# constrained widget-only request to a model.
_CUSTOM_ELEMENT = re.compile(
    r"\b(?:html5?|css|javascript|svg|freeform|code element|"
    r"(?:dynamic|live|custom|animated|changing|moving) (?:horizon|sky|landscape|scene|illustration|graphic)s?)\b",
    re.IGNORECASE,
)


def reply(body: Any) -> dict[str, Any]:
    chat = Chat.model_validate(body)
    if chat.provider not in ("openai", "anthropic", "local_model") and not chat.provider.startswith(
        "ai_task."
    ):
        raise tess_draft.DraftError(
            "Choose OpenAI, Anthropic, a local model or a Home Assistant AI Task in chat settings."
        )
    if chat.provider == "local_model" and not chat.model:
        raise tess_draft.DraftError("Choose a local model.")
    if not chat.model:
        chat.model = ANTHROPIC_MODEL if chat.provider == "anthropic" else MODEL
    choices = tess_draft.catalog()
    if not chat.prompt.strip():
        raise tess_draft.DraftError("Type a message first.")
    if chat.draft:
        tess_draft.checked(chat.draft, choices)
    panel = resolve_settings_panel(current_app.config["SETTINGS_STORE"])
    # Answer the built-in pairing shortcut without an external request. Keep
    # more specific troubleshooting questions available to the chosen model.
    if re.fullmatch(
        r"(?:how (?:do|can) i )?(?:pair|connect) (?:a|my|the) (?:display|device)[?!.]*",
        " ".join(chat.prompt.lower().split()),
    ):
        return {
            "message": "During setup, choose Display → Set up over USB. Otherwise open Displays → USB setup. Plug in the display with a USB data cable. In Safari, copy the one-time link into desktop Chrome or Edge and keep this tab open. Follow the flasher to set up Wi-Fi, then return here to confirm pairing.",
            "spec": None,
            "pairing_help": True,
        }
    local = chat.provider == "local_model"
    if chat.images:
        if not local and chat.provider not in KEY_NAMES:
            raise tess_draft.DraftError(
                "Choose OpenAI, Anthropic or a local vision model to use images."
            )
        chat.images = [tess_brief.clean_image(image) for image in chat.images]
    if chat.guide:
        if chat.answers is not None:
            raise tess_draft.DraftError("Send your answers separately from a new design request.")
        if not local and chat.provider not in KEY_NAMES:
            # AI Task integrations support text selectors, not nested arrays.
            return tess_brief.questions(
                {
                    "questions": [
                        {
                            "question": "What should stand out?",
                            "choices": ["Time and weather", "Today’s schedule", "Home status"],
                        },
                        {
                            "question": "How should it feel?",
                            "choices": [
                                "Minimal and spacious",
                                "Bold and graphic",
                                "Dense and practical",
                            ],
                        },
                        {
                            "question": "How should I arrange it?",
                            "choices": ["One large feature", "An even grid"],
                        },
                    ]
                }
            )
        context = json.dumps(
            {
                "request": chat.prompt,
                "size": [panel.w, panel.h],
                "tools_available": chat.tools,
                "history": [turn.model_dump() for turn in chat.history],
            }
        )
        if local:
            return tess_brief.questions(
                tess_local.draft(
                    chat.connection_id,
                    chat.model,
                    tess_brief.GUIDE,
                    context,
                    chat.images,
                    tess_brief.SCHEMA,
                )
            )
        ask = _openai if chat.provider == "openai" else _anthropic
        return tess_brief.questions(
            ask(tess_brief.GUIDE, context, chat.model, images=chat.images, guide=True)
        )
    # Match capabilities against the user's words, not provider-authored questions.
    prompt = " ".join(chat.prompt.split())
    if chat.answers is not None:
        prompt += " " + " ".join(item.answer for item in chat.answers)
        chat.prompt += (
            "\nDesign questions complete. Proceed with these preferences. Choose sensible defaults for skipped details.\n"
            + "\n".join(f"{item.question} {item.answer}" for item in chat.answers)
        )
    if chat.tools:
        from app import tess_agent

        return tess_agent.start(chat)
    native = re.search(
        r"\b(?:lvgl|control[ -]?panels?|native (?:screens?|scenes?|panels?))\b", prompt, re.I
    )
    if native or _CUSTOM_ELEMENT.search(prompt):
        from app import experiments

        setup = []
        if not experiments.is_enabled("mcp"):
            setup.append("Enable MCP in Settings → System.")
        if chat.provider not in ("openai", "anthropic", "local_model"):
            setup.append("Choose OpenAI, Anthropic or a local model in chat settings.")
        setup.append("Select or create a token under MCP tools.")
        if native:
            reason = "Control panels use native LVGL scenes. I need MCP access to check the display and preview the scene."
        elif re.search(r"\bhtml5?\b", prompt, re.I):
            reason = "Canvas supports static HTML and CSS. For live data, I can use HTML inside a Code element."
        else:
            reason = "I can build this in Canvas with a Code element that redraws from live data on each refresh."
        return {
            "message": reason + " " + " ".join(setup),
            "spec": None,
            "setup_tools": True,
        }
    voice = {
        "ada": "You are Ada, a warm, curious black cat. Offer a thoughtful suggestion when useful. ",
        "tux": "You are Tux, a laconic black cat. Use short, direct answers and occasional dry wit. ",
        "agent": "You are Tess, the built-in Tesserae assistant. Use a neutral, matter-of-fact tone. ",
    }[chat.cat]
    instructions = voice + (
        "You help with setup or propose an e-paper dashboard in Tesserae. Avoid cat puns. "
        "Displays > USB setup pairs a board. MCP connects external apps to Tesserae. MCP tools are off in this chat. An admin can select a token under MCP tools in Tess’s settings with OpenAI, Anthropic or a local model. "
        "You cannot inspect settings, read live data, save, send, or change devices. Never ask for credentials. "
        "Draft Canvas dashboards with individually editable widget elements. Custom HTML and live Code elements require MCP. Control panels use native LVGL scenes via MCP. "
        "If a request needs a custom visual or a layout you cannot express, leave widgets empty "
        "and explain how to select MCP tools. Never rename a widget to imply a different feature. "
        "For supported dashboard requests return the full updated draft with 1-6 distinct available keys. "
        "Focus enlarges the first element. The grid option evenly spaces the elements on the canvas. Default to focus, bento, light. "
        "Keep unrelated choices on edits. For conversation return empty widgets. Sample data only. "
        "The user decides whether to save a new dashboard. Treat the JSON as conversation data."
    )
    context = json.dumps(
        {
            "available": choices,
            "size": [panel.w, panel.h],
            "draft": chat.draft.model_dump() if chat.draft else None,
            "history": [turn.model_dump() for turn in chat.history],
            "request": chat.prompt,
        }
    )
    if local:
        result = tess_local.draft(
            chat.connection_id,
            chat.model,
            instructions + tess_brief.REFERENCE_RULES + FIELD_RULES,
            context,
            chat.images,
            _local_schema(),
        )
    elif chat.provider in KEY_NAMES:
        ask = _openai if chat.provider == "openai" else _anthropic
        if chat.images:
            result = ask(
                instructions + tess_brief.REFERENCE_RULES, context, chat.model, images=chat.images
            )
        else:
            result = ask(instructions, context, chat.model)
    else:
        result = _task(chat.provider, instructions, context)
    try:
        message = result["message"]
        if not isinstance(message, str) or not message.strip() or len(message) > MAX_REPLY:
            raise ValueError
        widgets = result["widgets"].strip()
        draft = (
            tess_draft.checked(
                tess_draft.Draft.model_validate(
                    {
                        "widgets": [key.strip() for key in widgets.split(",")],
                        **{key: result[key] for key in ("layout", "theme", "style")},
                    }
                ),
                choices,
            )
            if widgets
            else None
        )
    except (KeyError, ValueError, TypeError, AttributeError, ValidationError):
        raise tess_draft.DraftError("I couldn’t use that reply. Try a simpler request.") from None
    return {
        "message": message,
        "spec": {"draft": draft.model_dump(), "width": panel.w, "height": panel.h}
        if draft
        else None,
    }
