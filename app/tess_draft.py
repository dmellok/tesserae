"""Tess's sample-only Canvas drafts. The browser and the model can choose
widgets and appearance. Only the server builds elements for the editor.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from flask import current_app
from pydantic import BaseModel, ConfigDict, Field

from app.state.page_store import Page
from app.state.panel_store import CanvasLayout, Element

# Entries have gallery samples and can be configured in the Canvas editor.
WIDGETS = {
    "weather_now": "Weather",
    "weather_forecast": "Forecast",
    "weather_hourly": "Hourly weather",
    "clock_analog": "Clock",
    "clock_word": "Word clock",
    "clock_sunrise_sunset": "Sunrise",
    "calendar_week": "Week",
    "calendar_month": "Month",
    "calendar_day": "Agenda",
    "todo": "Tasks",
    "gtfs": "Departures",
    "picture_gallery": "Photos",
    "news_rss": "News",
    "ha_energy": "Energy",
    "ha_climate": "Climate",
    "ha_lights": "Lights",
    "ha_media": "Music",
    "ha_locks": "Locks",
    "ha_battery": "Batteries",
    "ha_sensor": "Sensors",
    "ha_entities": "Home status",
}
THEMES = ("light", "dark", "paper", "high-contrast", "bauhaus")
STYLES = ("bento", "editorial", "mono", "display")
LAYOUTS = ("focus", "grid")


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
    return {k: label for k, label in WIDGETS.items() if plugins.get(k)}


def checked(draft: Draft, choices: dict[str, str]) -> Draft:
    if draft.style not in STYLES or draft.theme not in THEMES:
        raise DraftError("Choose a supported style and colour scheme.")
    if len(set(draft.widgets)) != len(draft.widgets) or not all(
        k in choices for k in draft.widgets
    ):
        raise DraftError("Choose different widgets from the available list.")
    return draft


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
            raise DraftError("Home Assistant is unavailable. Reconnect it in Settings.") from None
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


class Starter(BaseModel):
    """Only fixed, bundled artwork can be copied by the starter picker."""

    model_config = ConfigDict(extra="forbid", strict=True)
    starter: Literal["fuji0", "fuji1", "peak0", "peak1", "garden0", "garden1", "solar0", "solar1"]


def illustrated(starter: Starter, save: bool) -> Page:
    import json
    from pathlib import Path

    from flask import url_for

    from app import page_assets

    key = starter.starter
    directory = Path(__file__).resolve().parents[1] / "static" / "tess-starters"
    layout = json.loads((directory / "layouts.json").read_text())[key]
    name = layout.pop("title")
    canvas = CanvasLayout.model_validate({**layout, "font": "outfit"})
    page_id = uuid.uuid4().hex[:12]
    if save:
        # A real page asset keeps the copy portable across exports and upgrades.
        asset = page_assets.save_bytes(
            current_app.config["DATA_ROOT"],
            page_id,
            (directory / (key + ".png")).read_bytes(),
            "image/png",
        )
        canvas.bg_image = str(asset["url"])
    else:
        canvas.bg_image = url_for("static", filename=f"tess-starters/{key}.png")
    return Page(
        id=page_id,
        name=name,
        test_display_w=canvas.w,
        test_display_h=canvas.h,
        layout_kind="canvas",
        canvas=canvas,
    )
