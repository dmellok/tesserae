"""A display's wake interval, and the dashboard on its glass.

How often a display wakes is set on the display and nowhere else (#629).
The resolution order, which ``app.rest_api``, ``app.trmnl_api``,
``app.bloomin8_api`` and ``app.next_update`` each follow:

1. the always-on cadence, for a device that never sleeps at all;
2. the device's stored interval (``sleep_interval_s``, or
   ``refresh_rate_s`` on the TRMNL kind);
3. the kind schema's default, then a transport-wide fallback.

``app.device_poll`` then pulls a wake earlier for a projected lineup
change or a widget's declared change, which is how a display that sleeps
for a day still lands on an 08:00 change.

From #144 until #629 a dashboard could declare its own
``sleep_interval_s`` (#144), and the display showing it woke on that
instead: a level between 1 and 2. One dashboard can be on several
displays, each with its own interval and hardware limits, so one number
on the dashboard could not be right for all of them (#625). That level is
gone. ``Page.sleep_interval_s`` is still read from stored data, so that
``app.wake_interval_migration`` can carry it onto the displays once and
so that the change can be undone, but nothing resolves a wake from it.

What stays here is what the migration and the dashboards page share: the
bounds a kind's firmware accepts, and which dashboard a display is
showing. "Showing" is the page behind the frame the device last had
rendered for it, which is what the latest-render record names.
"""

from __future__ import annotations

from typing import Any

from flask import current_app

from app.device_loader import Device

# The wake-interval field is ``sleep_interval_s`` on the REST kinds and
# ``refresh_rate_s`` on the TRMNL kind; whichever the kind declares carries
# the bounds its firmware accepts.
_INTERVAL_FIELDS = ("sleep_interval_s", "refresh_rate_s")


def schema_bounds(device: Device) -> tuple[int | None, int | None]:
    """The kind's declared wake-interval bounds, or ``(None, None)``."""
    schema = device.config_schema or {}
    spec: Any = None
    if isinstance(schema, dict):
        spec = next((schema[f] for f in _INTERVAL_FIELDS if isinstance(schema.get(f), dict)), None)
    if not isinstance(spec, dict):
        return None, None
    lo = spec.get("min")
    hi = spec.get("max")
    return (
        lo if isinstance(lo, int) and not isinstance(lo, bool) else None,
        hi if isinstance(hi, int) and not isinstance(hi, bool) else None,
    )


def displayed_page_id(device_id: str) -> str | None:
    """The page behind this device's most recent render, if any."""
    push_mgr = current_app.config.get("PUSH_MANAGER")
    if push_mgr is None:
        return None
    reader = getattr(push_mgr, "latest_render_for", None)
    if not callable(reader):
        return None
    latest = reader(device_id)
    page_id = (latest or {}).get("page_id")
    return page_id if isinstance(page_id, str) and page_id else None
