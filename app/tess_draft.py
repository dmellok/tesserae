"""Tess's sample-only Canvas drafts. The browser and the model can choose
widgets and appearance. Only the server builds elements for the editor.
"""

from __future__ import annotations

import re
import uuid
from typing import Any, Literal

from flask import current_app
from pydantic import BaseModel, ConfigDict, Field

from app.state.page_store import Page
from app.state.panel_store import CanvasLayout, Element

# Entries have gallery samples and can be configured in the Canvas editor.
# Longer phrases win, e.g. "word clock" ahead of "clock".
WIDGETS = {
    "weather_now": "Weather|temperature|conditions",
    "weather_forecast": "Forecast|weekly forecast|weather forecast",
    "weather_hourly": "Hourly weather|hourly forecast",
    "clock_analog": "Clock|analog clock|analogue clock|time",
    "clock_word": "Word clock",
    "clock_sunrise_sunset": "Sunrise|sunset|daylight",
    "calendar_week": "Week|weekly calendar|week calendar|calendar|schedule",
    "calendar_month": "Month|monthly calendar|month calendar",
    "calendar_day": "Agenda|day calendar|today's calendar|appointments",
    "todo": "Tasks|to do|to-do|todo|checklist",
    "gtfs": "Departures|trains|buses|transit|commute",
    "picture_gallery": "Photos|pictures|gallery|photo",
    "news_rss": "News|headlines|rss",
    "ha_energy": "Energy|solar|power",
    "ha_climate": "Climate|heating|thermostat",
    "ha_lights": "Lights|lighting",
    "ha_media": "Music|media",
    "ha_locks": "Locks",
    "ha_battery": "Batteries|battery",
    "ha_sensor": "Sensors|sensor",
    "ha_entities": "Home status|entities",
}
ALIASES = {s.lower(): k for k, names in WIDGETS.items() for s in names.split("|")}
MATCH = re.compile(
    r"\b(?:" + "|".join(map(re.escape, sorted(ALIASES, key=len, reverse=True))) + r")\b"
)
THEMES = ("light", "dark", "paper", "high-contrast", "bauhaus")
STYLES = ("bento", "editorial", "mono", "display")


class DraftError(ValueError):
    """Only these messages are intended for the editor."""


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    widgets: list[str] = Field(min_length=1, max_length=6)
    layout: Literal["focus", "grid"] = "focus"
    style: str = "bento"
    theme: str = "light"


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    draft: Draft
    width: int = Field(default=800, ge=100, le=4000)
    height: int = Field(default=480, ge=100, le=4000)
    name: str = Field(default="", max_length=80)


def catalog() -> dict[str, str]:
    plugins = current_app.config["PLUGIN_REGISTRY"]
    return {k: names.split("|")[0] for k, names in WIDGETS.items() if plugins.get(k)}


def checked(draft: Draft, choices: dict[str, str]) -> Draft:
    if draft.style not in STYLES or draft.theme not in THEMES:
        raise DraftError("Choose a supported style and colour scheme.")
    if len(set(draft.widgets)) != len(draft.widgets) or not all(
        k in choices for k in draft.widgets
    ):
        raise DraftError("Choose different widgets from the available list.")
    return draft


def local(prompt: str, previous: Draft | None) -> Draft:
    text = " ".join(prompt.lower().split()).replace("high contrast", "high-contrast")
    # Process "remove clock and add news" as two edits. A single list of
    # names replaces the current selection, unless an edit verb precedes it.
    clauses = re.split(r"\b(?:and|then)\s+(?=(?:add|drop|delete|remove|make|feature)\b)", text)
    draft = previous.model_dump() if previous else {}
    for field, words in (("theme", THEMES), ("style", STYLES), ("layout", ("grid", "focus"))):
        for word in words:
            if re.search(r"\b" + word + r"\b", text):
                draft[field] = word
    for clause in clauses:
        items = list(dict.fromkeys(ALIASES[m[0]] for m in MATCH.finditer(clause)))
        if not items:
            continue
        before = draft.get("widgets", [])
        if re.search(r"\b(remove|drop|without|delete)\b", clause):
            items = [k for k in before if k not in items]
        elif re.search(r"\b(add|include|append|plus)\b", clause):
            items = list(dict.fromkeys(before + items))
        elif re.search(r"\b(bigger|larger|first|focus|feature|highlight)\b", clause):
            items = list(dict.fromkeys(items + before))
            draft["layout"] = "focus"
        draft["widgets"] = items
    if not draft.get("widgets"):
        raise DraftError("Name at least one widget, such as weather, clock or agenda.")
    if len(draft["widgets"]) > 6:
        raise DraftError("Keep up to six widgets. Try removing one first.")
    result = Draft.model_validate(draft)
    if result == previous and not MATCH.search(text):
        raise DraftError("No change. Try “add sunrise”, “make clock larger” or “dark theme”.")
    return result


def home() -> tuple[Any, dict[str, str]]:
    core = current_app.config["PLUGIN_REGISTRY"].get("ha_core")
    ha = getattr(core, "server_module", None)
    tasks: dict[str, str] = {}
    if ha and ha.is_configured():
        try:
            for state in ha.get_states():
                key = state["entity_id"]
                if (
                    key.startswith("ai_task.")
                    and state.get("state") != "unavailable"
                    and state["attributes"].get("supported_features", 0) & 1
                ):
                    tasks[key] = ha.friendly_name(state)
        except Exception:
            raise DraftError(
                "Home Assistant is unavailable. Try local mode or reconnect in Settings."
            ) from None
    return ha, tasks


def boxes(w: int, h: int, count: int, focus: bool) -> list[tuple[int, int, int, int]]:
    """Tile integer pixels in bands across the longer axis. Rotate for portrait."""
    portrait = h > w
    length, cross = max(w, h), min(w, h)
    bands = (
        ([1, 1], [1, 2], [1, 3], [1, 2, 2], [1, 2, 3])
        if focus
        else ([1, 1], [1, 2], [2, 2], [2, 3], [2, 2, 2])
    )
    sizes = [1] if count == 1 else bands[count - 2]
    lead = (60 if count < 4 else 50) * length // 100 if focus and count > 1 else 0
    result = []
    start = 0
    for i, n in enumerate(sizes):
        end = (
            lead + (length - lead) * i // (len(sizes) - 1)
            if lead
            else length * (i + 1) // len(sizes)
        )
        for j in range(n):
            a, b = cross * j // n, cross * (j + 1) // n
            result.append(
                (a, start, b - a, end - start) if portrait else (start, a, end - start, b - a)
            )
        start = end
    return result


def build(req: Request) -> Page:
    choices = catalog()
    draft = checked(req.draft, choices)
    positions = boxes(req.width, req.height, len(draft.widgets), draft.layout == "focus")
    elements = [
        Element(id=uuid.uuid4().hex[:8], widget=key, x=x, y=y, w=w, h=h)
        for key, (x, y, w, h) in zip(draft.widgets, positions, strict=True)
    ]
    return Page(
        id=uuid.uuid4().hex[:12],
        name=req.name.strip() or " + ".join(choices[k] for k in draft.widgets[:3]),
        test_display_w=req.width,
        test_display_h=req.height,
        style=draft.style,
        theme=draft.theme,
        layout_kind="canvas",
        canvas=CanvasLayout(
            w=req.width, h=req.height, style=draft.style, theme=draft.theme, els=elements
        ),
    )
