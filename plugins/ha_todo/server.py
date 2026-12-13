"""ha_todo, items from a Home Assistant todo entity.

Thin widget over ha_core. Calls the ``todo.get_items`` service via
``call_service_with_response`` (HA 2024.5+) and shapes the result for
the client. Pulls the list's friendly name from the entity state in the
same fetch round-trip so the widget has both items + display title in
one place.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, tzinfo
from typing import Any

from flask import current_app

from app.tz_resolve import app_timezone


def _core() -> Any:
    plugin = current_app.config["PLUGIN_REGISTRY"].get("ha_core")
    return plugin.server_module if plugin is not None else None


def _timezone() -> tzinfo:
    """The zone "today" is told in: the one set under Settings."""
    return app_timezone()


def choices(name: str) -> list[dict[str, str]]:
    """Entity dropdown for the editor, filtered to todo entities."""
    core = _core()
    if name == "entity" and core is not None:
        return core.entity_choices(domains=("todo",))
    return []


def _normalise_item(raw: dict[str, Any]) -> dict[str, Any]:
    """Flatten HA's todo item into the shape the client expects.

    Some integrations include an iCal-style ``priority`` field (0-9,
    where 1-4 is high, 5 is medium, 6-9 is low, 0/missing is "no
    priority"). Forward it when it's there so the client can paint a
    priority dot."""
    priority = raw.get("priority")
    try:
        priority_n: int | None = int(priority) if priority not in (None, "") else None
    except (TypeError, ValueError):
        priority_n = None
    return {
        "uid": str(raw.get("uid") or ""),
        "summary": str(raw.get("summary") or "").strip(),
        "status": str(raw.get("status") or "needs_action"),
        "due": raw.get("due"),  # ISO datetime, ISO date, or None
        "description": str(raw.get("description") or "").strip(),
        "priority": priority_n,
    }


def _due_day(due: Any, tz: tzinfo) -> date | None:
    """The local calendar day an item is due: HA gives an ISO date, or an ISO
    datetime that is turned to the server's time zone first. None when the
    item has no due date or it cannot be read."""
    if not isinstance(due, str) or not due.strip():
        return None
    text = due.strip()
    try:
        if len(text) <= 10:
            return date.fromisoformat(text)
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.astimezone(tz).date() if moment.tzinfo is not None else moment.date()


def _due_filter(
    items: list[dict[str, Any]], options: dict[str, Any], *, today: date, tz: tzinfo
) -> list[dict[str, Any]]:
    """The items still to do that the cell's due-date options let through,
    in the order asked for. Nothing is changed in Home Assistant: an item
    left out here is only not shown.

    ``due_window`` is ``all`` (the default), ``today``, or ``days`` for
    today and the ``due_days`` days after it. Overdue items and items with
    no due date are each kept unless their switch is off; with the window
    at ``all`` and both switches on, every item passes, as before."""
    window = str(options.get("due_window") or "all")
    try:
        days = max(0, min(365, int(options.get("due_days") or 7)))
    except (TypeError, ValueError):
        days = 7
    last = None if window == "all" else today + timedelta(days=days if window == "days" else 0)
    keep_overdue = options.get("include_overdue") is not False
    keep_undated = options.get("include_undated") is not False

    kept: list[tuple[date | None, dict[str, Any]]] = []
    for item in items:
        day = _due_day(item.get("due"), tz)
        if day is None:
            if keep_undated:
                kept.append((day, item))
        elif day < today:
            if keep_overdue:
                kept.append((day, item))
        elif last is None or day <= last:
            kept.append((day, item))
    if str(options.get("sort") or "list") == "due":
        # Soonest first, the undated last; the list's own order within a day.
        kept.sort(key=lambda pair: (pair[0] is None, pair[0] or date.max))
    return [item for _day, item in kept]


def fetch(
    options: dict[str, Any], settings: dict[str, Any], *, ctx: dict[str, Any]
) -> dict[str, Any]:
    del settings, ctx
    core = _core()
    if core is None:
        return {"error": "Install the Home Assistant Core plugin to use this widget."}
    if not core.is_configured():
        return {
            "error": "Home Assistant is not configured, set URL + token in Settings → Widgets → Home Assistant Core."
        }

    entity_id = (options.get("entity_id") or "").strip()
    if not entity_id:
        return {"error": "Pick a todo list in the cell options."}
    if not entity_id.startswith("todo."):
        return {"error": f"{entity_id!r} isn't a todo entity."}

    max_items = max(1, min(20, int(options.get("max_items") or 8)))
    include_completed = bool(options.get("include_completed"))
    user_title = (options.get("title") or "").strip()

    # Pull the entity state for friendly_name + total-needs-action count.
    # We could derive the count from the items list below, but the state
    # is cheap and gives us a fallback display title without parsing
    # attributes downstream.
    try:
        state = core.get_state(entity_id)
    except Exception as err:
        return {"error": core.coerce_error(err)}

    list_title = user_title or core.friendly_name(state) or entity_id

    # Items live behind a service call, todo.get_items with the entity
    # as target. ``return_response`` makes HA echo the items back rather
    # than just emitting state changes.
    try:
        payload = core.call_service_with_response(
            "todo", "get_items", data={"entity_id": entity_id}
        )
    except Exception as err:
        return {"error": core.coerce_error(err)}

    response = payload.get("service_response") or {}
    bucket = response.get(entity_id) or {}
    raw_items = bucket.get("items") or []
    items = [_normalise_item(it) for it in raw_items if isinstance(it, dict)]

    every_needs_action = [it for it in items if it["status"] != "completed"]
    completed = [it for it in items if it["status"] == "completed"]
    # The due-date options choose and order what is still to do, before the
    # limit below is applied (#758).
    tz = _timezone()
    needs_action = _due_filter(every_needs_action, options, today=datetime.now(tz).date(), tz=tz)

    # Lead with needs_action; append completed at the tail only when the
    # user opted in. Truncate to max_items so widgets at xs/sm don't
    # spill, but keep the total counts honest in the header.
    shown: list[dict[str, Any]] = needs_action[:max_items]
    if include_completed:
        slack = max(0, max_items - len(shown))
        if slack:
            shown.extend(completed[:slack])

    return {
        "title": list_title,
        "entity_id": entity_id,
        "items": shown,
        # What the due-date options let through, so the header counts what
        # the cell is about; the rest of the list is in hidden_count.
        "needs_action_count": len(needs_action),
        "hidden_count": len(every_needs_action) - len(needs_action),
        "completed_count": len(completed),
        "total_count": len(items),
        "show_due": options.get("show_due") is not False,
    }
