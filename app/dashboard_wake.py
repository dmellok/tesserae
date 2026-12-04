"""The displays a dashboard is on and how often each wakes (#629).

How often a display wakes is set on the display. A dashboard used to carry
an override for it; in its place the Dashboards page lists, read-only, the
sleep interval of each display the dashboard is bound to, with a link to
where that is set (the suggestion in #625: it shows at a glance whether what
feeds the dashboard and what collects it keep the same time).

Each row also carries what sends or redraws the dashboard on that display,
so the page can warn when that happens more often than the display wakes.
The words and the arithmetic are the lineup editor's own
(``static/lineup_wake.js``), applied by ``static/dashboard_wake.js``.

Pure reads; nothing here writes.
"""

from __future__ import annotations

from typing import Any

from flask import current_app, url_for


def wake_label(minutes: int) -> str:
    """Minutes as the lineup editor writes a wake interval (``wakeMins`` in
    ``static/lineup_wake.js``): "60 min" up to an hour and a half, then
    "2 h", "1 day"."""
    n = max(1, int(minutes))
    if n <= 90:
        return f"{n} min"
    if n % 1440 == 0:
        return "1 day" if n == 1440 else f"{n // 1440} days"
    return f"{n // 60} h" + (f" {n % 60} min" if n % 60 else "")


def _feeds(page: Any, device_id: str, decks: list[Any]) -> list[dict[str, Any]]:
    """What puts ``page`` on ``device_id`` again and again: its own Updates,
    and each timed lineup on that display it is a member of. ``every`` is
    minutes between sends or redraws; ``dwell`` the minutes it is shown for
    in a rotation. A lineup that sends just before each wake (Smart sync) or
    once a day is left out, as the lineup editor leaves it out."""
    feeds: list[dict[str, Any]] = []
    refresh = int(getattr(page, "refresh_minutes", 0) or 0)
    if refresh > 0:
        feeds.append({"every": refresh, "noun": "updates"})
    for deck in decks:
        if not deck.enabled or device_id not in deck.device_ids:
            continue
        if deck.advance == "manual" or deck.advance_trigger == "daily":
            continue
        members = [m for m in deck.pages if m.page_id == page.id]
        if not members:
            continue
        if deck.advance_trigger == "interval" or len(deck.pages) == 1:
            if not deck.advance_smart_sync:
                feeds.append(
                    {"every": deck.advance_interval_minutes, "noun": "sends", "lineup": deck.name}
                )
            continue
        dwell = min(m.dwell_minutes or deck.advance_interval_minutes for m in members)
        feeds.append({"dwell": dwell, "lineup": deck.name})
    return feeds


def bound_displays(pages: list[Any], devices: Any) -> dict[str, list[dict[str, Any]]]:
    """For each dashboard, a row per display it is bound to:
    ``{id, name, sleeps, wake_minutes, text, url, feeds}``. ``text`` says how
    often the display wakes ("every 60 min"), or that it stays on."""
    from app.lineup_editor import display_caps

    if devices is None:
        return {}
    deck_store = current_app.config.get("DECK_STORE")
    try:
        decks = list(deck_store.all()) if deck_store is not None else []
    except Exception:
        current_app.logger.exception("dashboards: listing lineups for the wake rows failed")
        decks = []
    facts: dict[str, dict[str, Any] | None] = {}

    def fact(device_id: str) -> dict[str, Any] | None:
        if device_id not in facts:
            device = devices.devices.get(device_id)
            row: dict[str, Any] | None = None
            if device is not None:
                try:
                    caps = display_caps(device)
                except Exception:
                    current_app.logger.exception("dashboards: wake facts for %s failed", device_id)
                    caps = {}
                minutes = caps.get("wake_minutes")
                sleeps = bool(caps.get("sleeps"))
                if not sleeps:
                    text = "stays on"
                elif minutes:
                    text = f"every {wake_label(minutes)}"
                else:
                    text = "sleeps between wakes"
                row = {
                    "id": device.id,
                    "name": device.display_name,
                    "sleeps": sleeps,
                    "wake_minutes": minutes if sleeps else None,
                    "text": text,
                    "url": caps.get("wake_url")
                    or url_for("auth.device_page", instance_id=device.id) + "#timing",
                }
            facts[device_id] = row
        return facts[device_id]

    out: dict[str, list[dict[str, Any]]] = {}
    for page in pages:
        rows = []
        for device_id in dict.fromkeys(page.device_ids or []):
            row = fact(device_id)
            if row is not None:
                feeds = _feeds(page, device_id, decks) if row["wake_minutes"] else []
                rows.append({**row, "feeds": feeds})
        out[page.id] = rows
    return out


def wake_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """The Dashboards table's Wake cell for one dashboard: the interval of
    the displays it is on ("60 min", or "5 min to 1 day" when they differ)
    and the shortest in minutes, for sorting."""
    minutes = sorted({int(r["wake_minutes"]) for r in rows if r.get("wake_minutes")})
    if minutes:
        text = wake_label(minutes[0])
        if len(minutes) > 1:
            text += f" to {wake_label(minutes[-1])}"
        return {"text": text, "sort": minutes[0]}
    if rows and not any(r["sleeps"] for r in rows):
        return {"text": "stays on", "sort": 0}
    return {"text": "-", "sort": ""}
