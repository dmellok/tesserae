"""The Agent page at ``/agent``: connecting an AI agent, and what it has done.

MCP used to be one card far down Settings, System, which is where a switch
lives and not where a feature does. This page is its place in the sidebar. It
has two faces, and which one shows depends only on whether an agent has ever
called this server:

* nothing connected: three steps (pick the agent, paste what the page gives,
  say hello) and a line that waits for the first call, then turns the page
  over by itself;
* connected: what the agent is doing now, requests to try that are written
  for this server's own displays, and the dashboards it has made.

The switch, the token and the bridge's version live here too. The routes that
change them stay where they were (``app/settings/system_routes.py``), and
send the browser back here.

``connect_context`` is shared with the setup wizard, whose Assistant step offers
the same three steps (``templates/partials/_agent_connect.html``).

mypy --strict applies to this module, see pyproject.toml.
"""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlencode, urlsplit

from flask import (
    Blueprint,
    Flask,
    current_app,
    has_request_context,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from pydantic import ValidationError
from werkzeug.wrappers import Response

from app import (
    ada,
    agent_activity,
    agent_clients,
    agent_log,
    experiments,
    mcp_bridge,
    mcp_tokens,
    tess_agent,
    tess_draft,
    tess_local,
    tess_tools,
)
from app.state.settings_store import SettingsStore

# Same prefix as the activity feed (``/agent/activity.json``): one place in
# the address bar for everything about the agent.
bp = Blueprint("agent_page", __name__, url_prefix="/agent")

_EXPERIMENT = "mcp"

# Where the token routes leave the id of a token for the next page to show: a
# new one, or one that exists when Show was pressed (AGAIN_KEY says which).
# The id and not the value: the session is a cookie.
REVEAL_KEY = "_mcp_token_reveal"
AGAIN_KEY = "_mcp_token_again"

_BUILT_MAX = 6
_PROMPTS_MAX = 4
_LOG_RUNS = 20


def _settings() -> SettingsStore:
    store: SettingsStore = current_app.config["SETTINGS_STORE"]
    return store


def _server_url() -> str:
    """The address an agent on another computer reaches this server on: the
    one panels are given, not the browser's, which under a proxy is wrong."""
    fn = current_app.config.get("BASE_URL_FN")
    if fn is not None:
        try:
            base = str(fn() or "").rstrip("/")
        except Exception:
            base = ""
        if base:
            return base
    return f"{request.scheme}://{request.host}"


def _loopback_url(server_url: str) -> str:
    """The same server as an agent on this computer must address it. Only a
    caller that arrives over loopback is trusted without a token, so the
    address has to be the loopback one, whatever name the server also has."""
    port = urlsplit(server_url).port
    return f"http://127.0.0.1:{port}" if port else "http://127.0.0.1"


def connect_context(*, back_to: str, keep: dict[str, str] | None = None) -> dict[str, Any]:
    """What the three connect steps need, for the Agent page and the wizard.

    ``back_to`` is the path the token and switch forms return to, and ``keep``
    the query the page needs to stay as it is (``connect=1``). Reading this
    consumes a token left for it (one just made, or one that exists after
    Show): it is put in the snippets this once and is gone on the next load.
    """
    settings = _settings()
    tokens = mcp_tokens.list_tokens(settings)
    asked = str(session.pop(REVEAL_KEY, "") or "")
    shown = next((t for t in tokens if t.id == asked), None)
    revealed = shown.token if shown else ""
    again = bool(session.pop(AGAIN_KEY, False)) and bool(revealed)
    now = time.time()

    same_computer = request.args.get("where") == "same"
    server_url = _server_url()
    if same_computer:
        url, token = _loopback_url(server_url), None
    else:
        url, token = server_url, revealed or agent_clients.TOKEN_PLACEHOLDER

    wanted = request.args.get("agent") or ""
    found = agent_clients.snippets(url, token)
    current = wanted if any(s.key == wanted for s in found) else found[0].key
    kept = dict(keep or {})
    forward = {**kept, **({"where": "same"} if same_computer else {})}
    return {
        # Where the token and switch forms come back to, with the page's own
        # query, and that query again for the links inside the steps.
        "agent_next": back_to + (f"?{urlencode(forward)}" if forward else ""),
        "agent_keep_q": f"&{urlencode(kept)}" if kept else "",
        "agent_snippets": found,
        "agent_current": current,
        "agent_same_computer": same_computer,
        # none: nothing to paste yet; set: one exists and is not on this page;
        # shown: this page load carries it in its snippets, a new one or
        # (agent_token_again) the one that was already there.
        "agent_token_state": "shown" if revealed else ("set" if tokens else "none"),
        "agent_token_again": again,
        # The tokens without their values: a value reaches the page only in
        # the snippets, for the one that is shown.
        "agent_tokens": [
            {
                "id": t.id,
                "name": t.name,
                "made": _when(t.created_at, now) if t.created_at else "",
                "used": _when(t.last_used_at, now) if t.last_used_at else "",
                "shown": shown is not None and t.id == shown.id,
            }
            for t in tokens
        ],
        "agent_token_shown_name": shown.name if shown else "",
        "agent_token_name_max": mcp_tokens.NAME_MAX,
        "agent_bridge": mcp_bridge.status(settings),
        "agent_enabled": experiments.is_enabled(_EXPERIMENT),
        "agent_forced": experiments.env_override(_EXPERIMENT) is not None,
    }


def _displays() -> list[dict[str, Any]]:
    """Registered displays with their size, for prompts that name them."""
    from app.panel import device_panel

    registry = current_app.config.get("DEVICE_REGISTRY")
    if registry is None:
        return []
    out: list[dict[str, Any]] = []
    for device in registry.all():
        if device.kind_of is None:
            continue
        entry: dict[str, Any] = {"name": device.display_name, "size": ""}
        try:
            panel = device_panel(device)
        except Exception:
            panel = None
        if panel is not None:
            entry["size"] = f"{panel.w} × {panel.h}"
        out.append(entry)
    return sorted(out, key=lambda d: str(d["name"]).lower())


def _agent_pages() -> list[Any]:
    """Dashboards an agent made (``created_by == "mcp"``), newest first."""
    store = current_app.config.get("PAGE_STORE")
    if store is None:
        return []
    try:
        pages = [p for p in store.list() if getattr(p, "created_by", None) == "mcp"]
    except Exception:
        return []
    pages = [p for p in pages if not getattr(p, "archived", False)]
    return sorted(pages, key=lambda p: str(getattr(p, "updated_at", "") or ""), reverse=True)


def _prompts(displays: list[dict[str, Any]], pages: list[Any]) -> list[dict[str, str]]:
    """Requests to copy into an agent, naming what this server really has.

    A prompt that says "my Kitchen frame" works as pasted; one that says
    "your display" makes the person edit it first, and most will not.
    """
    out: list[dict[str, str]] = []
    if displays:
        first = displays[0]
        out.append(
            {
                "for": f"{first['name']} · {first['size']}" if first["size"] else first["name"],
                "text": (
                    f"Build a dashboard for my {first['name']} in Tesserae: today's "
                    "weather, the next three calendar events and the date."
                ),
            }
        )
    if len(displays) > 1:
        second = displays[1]
        out.append(
            {
                "for": f"{second['name']} · {second['size']}" if second["size"] else second["name"],
                "text": (
                    f"Make a board for my {second['name']} with a large clock and "
                    "tomorrow's forecast. Show me the preview before you send it."
                ),
            }
        )
    if pages:
        out.append(
            {
                "for": "A dashboard you have",
                "text": (
                    f"Look at my {pages[0].name} dashboard in Tesserae and tighten the "
                    "layout so nothing is clipped."
                ),
            }
        )
    if not displays:
        out.append(
            {
                "for": "No display yet",
                "text": (
                    "Build an 800 by 480 dashboard in Tesserae with a clock and the "
                    "weather, and show me the preview."
                ),
            }
        )
    out.append(
        {
            "for": "To look around",
            "text": "List my Tesserae displays and the widgets I can use on them.",
        }
    )
    return out[:_PROMPTS_MAX]


def _working() -> dict[str, Any] | None:
    """The run in flight, or None when the agent has gone quiet.

    A run is over once the surface has been silent for as long as the activity
    feed itself takes to close one, so this page and the editor's rail agree
    on what "now" means.
    """
    if not experiments.is_enabled(_EXPERIMENT):
        return None
    activity = agent_activity.bus()
    if activity.idle_for() >= agent_activity._RUN_IDLE_S:
        return None
    steps = activity.current_run()
    if not steps:
        return None
    names = agent_activity._page_names()
    for step in reversed(steps):
        if step.page_id and step.page_id in names:
            return {"page_id": step.page_id, "name": names[step.page_id], "label": steps[-1].label}
    return {"page_id": None, "name": "", "label": steps[-1].label}


def _span(seconds: int) -> str:
    """A length of time as a person says it: 40 s, 3 min, 1 h 20 min."""
    if seconds < 60:
        return f"{max(seconds, 1)} s"
    if seconds < 3600:
        return f"{seconds // 60} min"
    return f"{seconds // 3600} h {seconds % 3600 // 60} min"


def _count(n: int) -> str:
    """A count short enough for a tile: 950, 12k, 1.4M."""
    if n < 1000:
        return str(n)
    if n < 1_000_000:
        return f"{n / 1000:.1f}".rstrip("0").rstrip(".") + "k"
    return f"{n / 1_000_000:.1f}".rstrip("0").rstrip(".") + "M"


def _when(t: float, now: float) -> str:
    at, today = time.localtime(t), time.localtime(now)
    clock = time.strftime("%H:%M", at)
    if at[:3] == today[:3]:
        return f"Today {clock}"
    if at[0] == today[0]:
        return time.strftime("%-d %b", at) + f" {clock}"
    return time.strftime("%-d %b %Y", at) + f" {clock}"


def _tiles(window: dict[str, Any]) -> list[dict[str, str]]:
    calls = int(window["calls"])
    failed = int(window["errors"])
    return [
        {
            "n": _count(int(window["runs"])),
            "label": "builds",
            "help": "bursts of work, split by 45 s of quiet",
        },
        {
            "n": _count(calls),
            "label": "tool calls",
            "help": "every call the agent made to this server",
        },
        {
            "n": f"{round(100 * failed / calls)}%" if calls else "0%",
            "label": "calls that failed",
            "help": f"{failed} of {calls}",
        },
        {
            "n": _span(int(window["seconds"])) if window["runs"] else "0",
            "label": "working time",
            "help": "first call to last, each build",
        },
        {
            "n": "~" + _count(int(window["tokens"])),
            "label": "tokens, roughly",
            "help": "from the size of each call and its answer; the real count is in your agent",
        },
        {
            "n": _count(int(window["built"])),
            "label": "things worked on",
            "help": "dashboards and control panels it wrote to",
        },
    ]


def log_context() -> dict[str, Any]:
    """The kept log as the page shows it: the numbers, and the last runs with
    their lines. Empty until an agent has made a call since this was added."""
    entries = agent_activity.kept().entries()
    if not entries:
        return {"agent_stats": None, "agent_runs": []}
    now = time.time()
    numbers = agent_log.stats(entries, now=now)
    runs = agent_log.runs(entries, limit=_LOG_RUNS)
    for run in runs:
        run["when"] = _when(float(run["start"]), now)
        run["took"] = _span(int(run["seconds"]))
        run["tokens_text"] = "~" + _count(int(run["tokens"]))
        for line in run["lines"]:
            line["clock"] = time.strftime("%H:%M:%S", time.localtime(float(line["t"])))
    busiest = max(int(numbers["busiest"]), 1)
    for day in numbers["days"]:
        day["pct"] = round(100 * int(day["calls"]) / busiest)
    return {
        "agent_stats": {
            "week": _tiles(numbers["week"]),
            "month": _tiles(numbers["month"]),
            "top": numbers["top"],
            "top_most": max((int(t["calls"]) for t in numbers["top"]), default=1),
            "days": numbers["days"],
            "since": _when(float(numbers["since"]), now) if numbers["since"] else "",
            "notes": int(numbers["month"]["notes"]),
        },
        "agent_runs": runs,
    }


def _state_key(seen: bool, working: dict[str, Any] | None, pages: int) -> str:
    """What the page was drawn from, as one string. The page asks for it again
    every few seconds and reloads when it differs, so a first connection, a
    run starting or a new dashboard all show without a click."""
    page_id = (working or {}).get("page_id") or ""
    return f"{int(seen)}|{int(working is not None)}|{page_id}|{pages}"


def poll_state() -> str:
    """The state key as it stands now, for a page that is not this one (the
    wizard’s Assistant step) to carry and compare against ``/agent/status.json``."""
    bridge = mcp_bridge.status(_settings())
    return _state_key(bool(bridge["seen"]), _working(), len(_agent_pages()))


@bp.get("")
def index() -> str:
    again = request.args.get("connect") == "1"
    ctx = connect_context(back_to=request.path, keep={"connect": "1"} if again else None)
    bridge = ctx["agent_bridge"]
    displays = _displays()
    pages = _agent_pages()
    working = _working()
    composer = experiments.is_enabled("composer")
    return render_template(
        "agent.html",
        **ctx,
        # ``?connect=1`` shows the three steps to someone who is already
        # connected and wants a second agent on it.
        agent_show_connect=not bridge["seen"] or again,
        agent_working=working,
        agent_prompts=_prompts(displays, pages),
        agent_pages=pages[:_BUILT_MAX],
        agent_canvas_editor=composer,
        agent_state=_state_key(bool(bridge["seen"]), working, len(pages)),
        **log_context(),
    )


@bp.post("/log/clear")
def log_clear() -> Response:
    """Forget the kept log: every call, note and line said. The dashboards
    an agent made are not touched."""
    agent_activity.kept().clear()
    return redirect(url_for("agent_page.index") + "#agent-log")


@bp.get("/status.json")
def status() -> Response:
    """The page's own state key, and whether an agent has connected. Polled by
    the Agent page and the wizard’s Assistant step. Cheap: a settings read, the
    in-memory activity bus and the page list."""
    bridge = mcp_bridge.status(_settings())
    working = _working()
    pages = _agent_pages()
    return jsonify(
        {
            "seen": bool(bridge["seen"]),
            "working": working is not None,
            "pages": len(pages),
            "state": _state_key(bool(bridge["seen"]), working, len(pages)),
        }
    )


@bp.app_context_processor
def chat_context() -> dict[str, bool]:
    return {"chat_enabled": has_request_context() and request.cookies.get("tesserae_chat") == "1"}


@bp.post("/ada/toggle")
def chat_toggle() -> Response:
    target = (
        url_for("onboarding.step", step="agent")
        if request.form.get("wizard") == "1"
        else url_for("agent_page.index")
    )
    response = redirect(target)
    # This is a browser preference, independent of permission to use MCP.
    path = request.script_root or "/"
    if request.form.get("enabled") == "1":
        response.set_cookie(
            "tesserae_chat", "1", max_age=365 * 86400, path=path, httponly=True, samesite="Lax"
        )
    else:
        session.pop(tess_tools.GRANT, None)
        response.delete_cookie("tesserae_chat", path=path)
    return response


@bp.before_request
def chat_gate() -> Response | None:
    if (
        request.endpoint
        in {
            "agent_page.ada_options",
            "agent_page.ada_canvas",
            "agent_page.ada_tasks",
            "agent_page.ada_chat",
            "agent_page.ada_access",
            "agent_page.ada_step",
        }
        and request.cookies.get("tesserae_chat") != "1"
    ):
        return current_app.make_response(
            (jsonify(error="Enable floating chat on the Agent page first."), 403)
        )
    return None


@bp.route("/ada/options", methods=["GET", "POST"])
def ada_options() -> Response:
    provider = request.args.get("provider", "")
    if request.method == "POST":
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return current_app.make_response((jsonify(error="Check the key."), 400))
        provider = body.get("provider", "openai")
        test = body.get("test") is True
        model = body.get("model", ada.MODEL)
        if test and (provider not in ("openai", "local_model") or not isinstance(model, str)):
            return current_app.make_response((jsonify(error="Check the chat model."), 400))
        try:
            if provider == "local_model" and test:
                ada.test_local(body.get("connection_id", ""), model)
            elif provider == "local_model":
                tess_local.configure(body)
                if (
                    body.get("refresh") is not True
                    and session.get(tess_tools.GRANT, {}).get("provider") == provider
                ):
                    session.pop(tess_tools.GRANT, None)
            elif test and "key" not in body:
                ada.test_openai(model)
            elif isinstance(body.get("key"), str) and (not test or body["key"].strip()):
                ada.save_key(body["key"].strip(), provider, test_model=model if test else None)
                if session.get(tess_tools.GRANT, {}).get("provider") == provider:
                    session.pop(tess_tools.GRANT, None)
            else:
                return current_app.make_response((jsonify(error="Check the key."), 400))
        except tess_draft.DraftError as exc:
            return current_app.make_response((jsonify(error=str(exc)), 422))
    response = jsonify(**ada.options(load_claude=provider == "anthropic"), mcp=tess_tools.access())
    response.cache_control.no_store = True
    return response


@bp.post("/ada/access")
def ada_access() -> Response:
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get("token_id"), str):
        return current_app.make_response((jsonify(error="Choose an MCP token."), 400))
    try:
        tess_tools.grant(
            body.get("provider", ""), body["token_id"], connection_id=body.get("connection_id", "")
        )
    except tess_draft.DraftError as exc:
        return current_app.make_response((jsonify(error=str(exc)), 422))
    response = jsonify(tess_tools.access())
    response.cache_control.no_store = True
    return response


@bp.post("/ada/step")
def ada_step() -> Response:
    body = request.get_json(silent=True)
    if (
        not isinstance(body, dict)
        or set(body) != {"ticket", "action"}
        or not all(isinstance(v, str) for v in body.values())
    ):
        return current_app.make_response((jsonify(error="Invalid tool confirmation."), 400))
    try:
        response = jsonify(tess_agent.resume(body["ticket"], body["action"]))
    except tess_draft.DraftError as exc:
        return current_app.make_response((jsonify(error=str(exc)), 422))
    response.cache_control.no_store = True
    return response


@bp.get("/ada/tasks")
def ada_tasks() -> Response:
    try:
        response = jsonify(tasks=tess_draft.home()[1])
    except tess_draft.DraftError as exc:
        return current_app.make_response((jsonify(error=str(exc)), 503))
    response.cache_control.no_store = True
    return response


@bp.post("/ada/chat")
def ada_chat() -> Response:
    # Three inline reference images plus the bounded text conversation.
    if request.content_length and request.content_length > 5_000_000:
        return current_app.make_response((jsonify(error="Use fewer or smaller references."), 413))
    try:
        body = request.get_json(silent=True)
        result = ada.reply(body)
        response = jsonify(result)
        from app import heartbeat

        heartbeat.used("tess")
        if (
            isinstance(body, dict)
            and body.get("provider") == "local_model"
            and not result.get("pairing_help")
        ):
            heartbeat.used("tess_local")
    except tess_draft.DraftError as exc:
        return current_app.make_response((jsonify(error=str(exc)), 422))
    except ValidationError:
        return current_app.make_response((jsonify(error="Check the message and draft."), 400))
    response.cache_control.no_store = True
    return response


@bp.post("/ada/canvas/preview", defaults={"save": False})
@bp.post("/ada/canvas/create", defaults={"save": True})
def ada_canvas(save: bool) -> Response:
    from app.composer import _render_canvas

    if not experiments.is_enabled("composer"):
        return current_app.make_response(
            (jsonify(error="Enable Canvas in Settings → System."), 422)
        )
    try:
        body = request.get_json(silent=True)
        if isinstance(body, dict) and "starter" in body:
            page = tess_draft.illustrated(tess_draft.Starter.model_validate(body), save)
        else:
            page = tess_draft.build(tess_draft.Request.model_validate(body))
    except tess_draft.DraftError as exc:
        return current_app.make_response((jsonify(error=str(exc)), 422))
    except ValidationError:
        return current_app.make_response(
            (jsonify(error="Check the display size and widgets."), 400)
        )
    if save:
        from app import heartbeat

        current_app.config["PAGE_STORE"].save(page)
        heartbeat.used("tess_canvas")
        return jsonify(url=url_for("panels.editor", canvas_id=page.id))
    assert page.canvas is not None
    width, height = page.canvas.w, page.canvas.h
    html = _render_canvas(page.canvas, target_w=width, target_h=height, sample_widgets=True)
    response = jsonify(html=html, name=page.name, width=width, height=height)
    response.cache_control.no_store = True
    return response


def register(app: Flask) -> None:
    app.register_blueprint(bp)
