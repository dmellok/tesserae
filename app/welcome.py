"""An editable first dashboard with no external feeds or credentials."""

import uuid
from typing import Any

from app.device_loader import Device, DeviceRegistry
from app.panel import resolve_panel_for_page, resolve_settings_panel
from app.plugin_loader import PluginRegistry
from app.state.page_store import Cell, Page
from app.state.settings_store import SettingsStore


def welcome_page(
    page_id: str,
    device: Device | None,
    devices: DeviceRegistry,
    settings: SettingsStore,
    plugins: PluginRegistry,
) -> Page:
    page = Page(
        id=page_id,
        name=f"Welcome · {device.display_name}" if device else "Welcome",
        device_ids=[device.id] if device else [],
        style="bento",
        # Only refresh while showing. Keep the hardware wake interval.
        refresh_minutes=360,
    )
    panel = (
        resolve_panel_for_page(page, devices, settings)
        if device
        else resolve_settings_panel(settings)
    )
    w, h = panel.w, panel.h

    def add(plugin: str, y: int, height: int, **options: Any) -> None:
        cell = Cell(
            id=uuid.uuid4().hex[:8], plugin=plugin, x=0, y=y, w=w, h=height, options=options
        )
        if plugin == "date_scenic" and plugins.get_font("archivo"):
            cell.font = "archivo"
        page.cells.append(cell)

    if not plugins.get("date_scenic"):
        add("clock_analog", 0, h)
        return page

    kind = devices.get(device.kind_of) if device and device.kind_of else None
    label = device.display_name if device else ""
    if device and kind and label == device.id:
        label = kind.name
    # The original E1002 gallery print has 310 rows of art and 170 of type.
    # Make both editable, so the owner can replace either part independently.
    if h >= 2:
        split = min(h - 1, max(1, round(h * 310 / 480)))
        add("date_scenic", 0, split, view="print")
        add("date_scenic", split, h - split, view="date", label=label)
    else:
        add("date_scenic", 0, h, label=label)
    return page
