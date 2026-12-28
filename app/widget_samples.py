"""Hand-written dummy payloads for the dev widget gallery.

The ``/_test/widgets`` gallery passes ``?sample=1`` through to
``/_test/render`` so a reviewer can scan every variant of every widget
without configuring HA, Spotify, or whatever upstream a given widget
talks to. When the flag is set, ``_fetch_plugin_data`` looks the
plugin id up in ``SAMPLES`` first and returns that frozen payload
instead of calling the widget's own ``fetch()``.

Widgets that already talk to a public API in their default config
(weather → Open-Meteo, news → reddit/HN, F1 → Ergast, etc.) don't
need an entry here, their normal ``fetch()`` produces useful output
in the gallery already. Only add a sample when the widget would
otherwise be blank or error-stating in the gallery.

The payload shape must match the widget's ``fetch()`` return, same
keys, same nesting. If you change a widget's data contract, update
its sample too or the gallery will render a stale frame that masks
the regression.
"""

from __future__ import annotations

import copy
from typing import Any


def _ha_energy() -> dict[str, Any]:
    return {
        "label": "Home",
        "place": "Home",
        "time": "14:32",
        "solar_w": 3480.0,
        "grid_w": -1240.0,
        "battery_w": 820.0,
        "house_w": 1420.0,
        "battery_soc": 78.5,
        "solar_today_kwh": 22.4,
        "flow": "solar",
        "sparkline": [
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            120.0,
            480.0,
            1100.0,
            2050.0,
            2840.0,
            3320.0,
            3680.0,
            3920.0,
            4080.0,
            4120.0,
            3980.0,
            3760.0,
            3480.0,
            3120.0,
            2680.0,
            2240.0,
            1820.0,
            1380.0,
            980.0,
            640.0,
            360.0,
            180.0,
            60.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
        ],
    }


def _ha_battery() -> dict[str, Any]:
    low_t, crit_t = 30, 15
    raw: list[tuple[str, int]] = [
        ("Front Door Lock", 87),
        ("Living Room Sensor", 64),
        ("Kitchen Motion", 42),
        ("Back Door Sensor", 28),  # should flag low
        ("Garage Tilt", 91),
        ("Mailbox Sensor", 55),
    ]
    # The client reads ``low`` / ``critical`` as booleans (statusAccent
    # returns red/yellow/green from them), so the sample has to compute
    # them against the thresholds the same way the real server does -
    # otherwise every tile renders as "ok" green.
    items: list[dict[str, Any]] = [
        {"name": name, "level": level, "low": level < low_t, "critical": level < crit_t}
        for name, level in raw
    ]
    levels: list[int] = [level for _name, level in raw]
    # 10 buckets of 10 % each, that's what the d4 Data view paints
    # as its histogram. Without it the chart area stays blank.
    histogram = [0] * 10
    for lvl in levels:
        histogram[min(9, lvl // 10)] += 1
    return {
        "label": "Batteries",
        "time": "14:32",
        "low_threshold": 30,
        "critical_threshold": 15,
        "summary": {
            "count": len(items),
            "shown": len(items),
            "avg": sum(levels) / len(levels),
            "low": sum(1 for lvl in levels if lvl < 30),
            "critical": sum(1 for lvl in levels if lvl < 15),
            "histogram": histogram,
        },
        "items": items,
    }


_CAMERA_SAMPLE_DATA_URL = (
    "data:image/svg+xml;utf8,"
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 320 180'>"
    "<rect width='320' height='180' fill='%231f2933'/>"
    "<rect x='30' y='110' width='90' height='40' fill='%23556070'/>"
    "<polygon points='30,110 75,80 120,110' fill='%23394353'/>"
    "<rect x='160' y='90' width='130' height='60' fill='%23485061'/>"
    "<polygon points='160,90 225,55 290,90' fill='%23394353'/>"
    "<circle cx='250' cy='40' r='12' fill='%23e8c98a'/>"
    "<text x='10' y='20' font-family='monospace' font-size='10' fill='%23e8c98a'>FRONT DOOR · LIVE</text>"
    "</svg>"
)


def _ha_dashboard() -> dict[str, Any]:
    # Matches ha_dashboard.server's frame shape. The frame is drawn here
    # rather than captured, since the gallery has no Home Assistant to open:
    # a light dashboard of tiles with the header already cropped away.
    import base64
    import io

    from PIL import Image, ImageDraw

    w, h = 640, 400
    im = Image.new("RGB", (w, h), (250, 250, 250))
    draw = ImageDraw.Draw(im)
    tiles = [
        ("Living room", "21.5 °C"),
        ("Humidity", "46 %"),
        ("Solar", "3.4 kW"),
        ("Front door", "Locked"),
        ("Lights", "3 on"),
        ("Washer", "Done"),
    ]
    cols, rows, pad = 3, 2, 16
    tw = (w - pad * (cols + 1)) // cols
    th = (h - pad * (rows + 1)) // rows
    for i, (name, value) in enumerate(tiles):
        x = pad + (i % cols) * (tw + pad)
        y = pad + (i // cols) * (th + pad)
        draw.rounded_rectangle(
            (x, y, x + tw, y + th), radius=12, fill=(255, 255, 255), outline=(224, 224, 224)
        )
        draw.text((x + 16, y + 16), name, fill=(96, 96, 96))
        draw.text((x + 16, y + th // 2), value, fill=(33, 33, 33))
    out = io.BytesIO()
    im.save(out, format="PNG", optimize=True)
    return {
        "frame": "data:image/png;base64," + base64.b64encode(out.getvalue()).decode("ascii"),
        "w": w,
        "h": h,
        "path": "/lovelace/0",
        "rendered_at": 0.0,
        "stale": False,
    }


def _ha_camera() -> dict[str, Any]:
    # Matches the server shape: ``{label, items: [{...}, ...]}``. The
    # client unwraps ``items[0]`` to drive the hero, multi-camera
    # rendering is a future iteration.
    return {
        "label": "Cameras",
        "items": [
            {
                "entity_id": "camera.front_door",
                "name": "Front Door",
                "image_url": _CAMERA_SAMPLE_DATA_URL,
                "last_updated": "2026-06-03T14:30:12+00:00",
                "last_changed": "2026-06-03T14:30:12+00:00",
                "state": "recording",
                "motion": True,
            },
        ],
    }


def _ha_climate() -> dict[str, Any]:
    return {
        "title": "Climate",
        "items": [
            {
                "name": "Living Room",
                "mode": "heat",
                "mode_label": "Heat",
                "action": "heating",
                "icon": "thermometer-hot",
                "current": "20.5",
                "target": "21.0",
                "target_high": None,
                "target_low": None,
                "unit": "°C",
            },
            {
                "name": "Bedroom",
                "mode": "auto",
                "mode_label": "Auto",
                "action": "idle",
                "icon": "thermometer",
                "current": "19.8",
                "target_low": "18.0",
                "target_high": "22.0",
                "target": None,
                "unit": "°C",
            },
        ],
    }


def _ha_entities() -> dict[str, Any]:
    return {
        "title": "Entities",
        "items": [
            {"name": "Living Room Lamp", "label": "On", "status": "on", "icon": "lightbulb"},
            {"name": "Front Door", "label": "Locked", "status": "secure", "icon": "lock"},
            {"name": "Outdoor Temp", "label": "16.4 °C", "status": "info", "icon": "thermometer"},
            {
                "name": "Washing Machine",
                "label": "Running",
                "status": "on",
                "icon": "washing-machine",
            },
            {"name": "Garage Door", "label": "Closed", "status": "secure", "icon": "garage"},
        ],
    }


def _ha_history() -> dict[str, Any]:
    def _curve(base: float, amp: float, phase: float, n: int = 48) -> list[float]:
        import math

        return [round(base + amp * math.sin(phase + i / n * math.pi * 2), 2) for i in range(n)]

    # Clock labels matching the curve length: the chart's x-axis plots
    # these, so a sample without them would preview an axis the real
    # widget no longer draws.
    times = [f"{(i // 2) % 24:02d}:{(i % 2) * 30:02d}" for i in range(48)]

    return {
        "title": "History",
        "hours": 24,
        "items": [
            {
                "name": "Living Room Temp",
                "unit": "°C",
                "current": "20.5",
                "values": _curve(20.4, 0.9, 0.4),
                "times": times,
                "min": "19.5",
                "max": "21.3",
                "trend": "up",
                "sparse": False,
            },
            {
                "name": "Humidity",
                "unit": "%",
                "current": "48",
                "values": _curve(48, 4.0, 1.8),
                "times": times,
                "min": "44",
                "max": "52",
                "trend": "flat",
                "sparse": False,
            },
        ],
    }


def _ha_lights() -> dict[str, Any]:
    return {
        "place": "Home",
        "time": "14:32",
        "total": 8,
        "on_count": 3,
        "lights": [
            {
                "entity_id": "light.living_room",
                "name": "Living Room",
                "on": True,
                "brightness_pct": 80,
            },
            {"entity_id": "light.kitchen", "name": "Kitchen", "on": True, "brightness_pct": 100},
            {"entity_id": "light.hallway", "name": "Hallway", "on": True, "brightness_pct": 35},
            {"entity_id": "light.bedroom", "name": "Bedroom", "on": False, "brightness_pct": 0},
            {"entity_id": "light.bathroom", "name": "Bathroom", "on": False, "brightness_pct": 0},
            {"entity_id": "light.office", "name": "Office", "on": False, "brightness_pct": 0},
            {"entity_id": "light.porch", "name": "Porch", "on": False, "brightness_pct": 0},
            {"entity_id": "light.garage", "name": "Garage", "on": False, "brightness_pct": 0},
        ],
    }


def _ha_locks() -> dict[str, Any]:
    return {
        "place": "Home",
        "time": "14:32",
        "summary": {"secured": 4, "unsecured": 1, "total": 5},
        "entries": [
            {"name": "Front Door", "kind": "lock", "state": "locked", "secured": True},
            {"name": "Back Door", "kind": "lock", "state": "locked", "secured": True},
            {"name": "Garage", "kind": "garage", "state": "closed", "secured": True},
            {"name": "Office Window", "kind": "window", "state": "open", "secured": False},
            {"name": "Patio Door", "kind": "door", "state": "closed", "secured": True},
        ],
    }


def _ha_media() -> dict[str, Any]:
    return {
        "entity_id": "media_player.living_room",
        "name": "Living Room",
        "state": "playing",
        "source": "Spotify",
        "title": "Light Years",
        "artist": "The National",
        "album": "Sleep Well Beast",
        "art_url": "",
        "media_duration": 248,
        "media_position": 92,
        "position_pct": 37,
        "show_progress": True,
        "volume_pct": 64,
    }


def _ha_sensor() -> dict[str, Any]:
    return {
        "title": "Sensors",
        "items": [
            {
                "name": "Outdoor Temp",
                "value": "16.4",
                "unit": "°C",
                "icon": "thermometer",
                "unavailable": False,
            },
            {
                "name": "Indoor Humidity",
                "value": "48",
                "unit": "%",
                "icon": "drop",
                "unavailable": False,
            },
            {"name": "CO₂", "value": "612", "unit": "ppm", "icon": "wind", "unavailable": False},
            {
                "name": "Living Room Lux",
                "value": "284",
                "unit": "lx",
                "icon": "sun",
                "unavailable": False,
            },
        ],
    }


def _ha_zones() -> dict[str, Any]:
    return {
        "label": "Family",
        "time": "14:32",
        "summary": {"home": 2, "away": 2, "total": 4},
        "items": [
            {
                "entity_id": "person.alex",
                "name": "Alex",
                "state": "home",
                "entity_picture": "",
                "last_changed": "2026-06-03T08:12:00+00:00",
                "history": ["home"] * 16 + ["not_home"] * 8,
            },
            {
                "entity_id": "person.jordan",
                "name": "Jordan",
                "state": "Work",
                "entity_picture": "",
                "last_changed": "2026-06-03T09:04:00+00:00",
                "history": ["home"] * 9 + ["Work"] * 15,
            },
            {
                "entity_id": "person.sam",
                "name": "Sam",
                "state": "home",
                "entity_picture": "",
                "last_changed": "2026-06-03T13:51:00+00:00",
                "history": ["School"] * 9 + ["home"] * 15,
            },
            {
                "entity_id": "person.casey",
                "name": "Casey",
                "state": "not_home",
                "entity_picture": "",
                "last_changed": "2026-06-03T11:22:00+00:00",
                "history": ["home"] * 6 + ["not_home"] * 18,
            },
        ],
    }


def _ha_todo() -> dict[str, Any]:
    # Mix of needs-action and completed items + a couple of due dates
    # so all four variants have something to render in the gallery.
    # Dates are seeded relative to a fixed near-term so OVERDUE / TODAY /
    # TOMORROW labels render in the sample even though the gallery
    # snapshot is taken at one moment in time.
    items: list[dict[str, Any]] = [
        {"uid": "1", "summary": "Milk", "status": "needs_action", "due": None, "description": ""},
        {
            "uid": "2",
            "summary": "Pay the electric bill",
            "status": "needs_action",
            "due": "2026-06-04",
            "description": "",
        },
        {
            "uid": "3",
            "summary": "Vacuum the rug",
            "status": "needs_action",
            "due": "2026-06-03",
            "description": "",
        },
        {
            "uid": "4",
            "summary": "Refill prescription",
            "status": "needs_action",
            "due": "2026-06-10",
            "description": "",
        },
        {
            "uid": "5",
            "summary": "Order birthday card",
            "status": "needs_action",
            "due": None,
            "description": "",
        },
        {
            "uid": "6",
            "summary": "Replace smoke-alarm battery",
            "status": "completed",
            "due": None,
            "description": "",
        },
    ]
    return {
        "title": "Shopping list",
        "entity_id": "todo.shopping_list",
        "items": items,
        "needs_action_count": sum(1 for it in items if it["status"] != "completed"),
        "completed_count": sum(1 for it in items if it["status"] == "completed"),
        "total_count": len(items),
    }


def _todo() -> dict[str, Any]:
    return {
        "list_name": "Today",
        "items": [
            {"text": "Walk the dog", "completed_at": "2026-06-05T07:42:00"},
            {"text": "Review the v0.20 plan", "completed_at": None},
            {"text": "Order new MicroSD for the dev panel", "completed_at": None},
            {"text": "Reply to home insurance email", "completed_at": None},
            {"text": "Pick up dry-cleaning", "completed_at": "2026-06-05T11:18:00"},
        ],
    }


_GALLERY_SAMPLE_DATA_URL = (
    "data:image/svg+xml;utf8,"
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 600 400'>"
    "<defs><radialGradient id='g' cx='30%25' cy='35%25' r='75%25'>"
    "<stop offset='0%25' stop-color='%23f4dbb1'/>"
    "<stop offset='60%25' stop-color='%23c97a4a'/>"
    "<stop offset='100%25' stop-color='%231e1b2e'/></radialGradient></defs>"
    "<rect width='600' height='400' fill='url(%23g)'/>"
    "<polygon points='0,400 240,180 380,260 600,140 600,400' fill='%231e1b2e' opacity='0.85'/>"
    "<polygon points='0,400 160,290 320,330 480,260 600,310 600,400' fill='%23120f1f'/>"
    "<circle cx='160' cy='110' r='38' fill='%23f4dbb1' opacity='0.85'/>"
    "</svg>"
)


def _picture_gallery() -> dict[str, Any]:
    # Single inline SVG so the widget paints its hero image instead of
    # the "no images" placeholder. The widget reads from `data.url`
    # (the public URL of the chosen file) and an optional `filename`
    # for the overlay caption.
    return {
        "url": _GALLERY_SAMPLE_DATA_URL,
        "filename": "dusk-over-the-range.png",
    }


def _calendar_schedule() -> dict[str, Any]:
    """Synthetic agenda fixture that mimics a busy school-and-work
    week. Used to paint the dev gallery + catalog preview for the
    ``calendar_schedule`` community widget without needing a live ICS
    feed configured."""
    # Use placeholder date metadata; the widget reads these fields
    # straight from the dict, so we don't need to derive them from a
    # real date (the live path does that itself).
    return {
        "now": "2026-10-01T08:00:00+00:00",
        "tz": "UTC",
        "time_format": "12h",
        "show_location": True,
        "show_dot_color": True,
        "count": 13,
        "days": [
            {
                "date_iso": "2026-10-01",
                "day_of_month": 1,
                "day_of_week_short": "FRI",
                "month_short": "OCT",
                "is_today": True,
                "is_tomorrow": False,
                "events": [
                    {
                        "summary": "PTO Book Fair",
                        "all_day": True,
                        "colour": "#3366CC",
                        "feed_name": "School",
                    },
                    {
                        "summary": "Day A (Week 4)",
                        "all_day": True,
                        "colour": "#C2185B",
                        "feed_name": "Calendar",
                    },
                    {
                        "summary": "PTO Fall Family Night",
                        "all_day": False,
                        "colour": "#3366CC",
                        "feed_name": "School",
                        "start_local": "2026-10-01T18:00:00-04:00",
                        "end_local": "2026-10-01T19:00:00-04:00",
                    },
                ],
            },
            {
                "date_iso": "2026-10-02",
                "day_of_month": 2,
                "day_of_week_short": "SAT",
                "month_short": "OCT",
                "is_today": False,
                "is_tomorrow": True,
                "events": [
                    {
                        "summary": "PTO Book Fair",
                        "all_day": True,
                        "colour": "#3366CC",
                        "feed_name": "School",
                    },
                ],
            },
            {
                "date_iso": "2026-10-03",
                "day_of_month": 3,
                "day_of_week_short": "SUN",
                "month_short": "OCT",
                "is_today": False,
                "is_tomorrow": False,
                "events": [
                    {
                        "summary": "PTO Book Fair",
                        "all_day": True,
                        "colour": "#3366CC",
                        "feed_name": "School",
                    },
                ],
            },
            {
                "date_iso": "2026-10-04",
                "day_of_month": 4,
                "day_of_week_short": "MON",
                "month_short": "OCT",
                "is_today": False,
                "is_tomorrow": False,
                "events": [
                    {
                        "summary": "PTO Book Fair",
                        "all_day": True,
                        "colour": "#3366CC",
                        "feed_name": "School",
                    },
                    {
                        "summary": "Week of Respect (WHS theme days)",
                        "all_day": True,
                        "colour": "#C2185B",
                        "feed_name": "Calendar",
                    },
                    {
                        "summary": "Day B",
                        "all_day": True,
                        "colour": "#C2185B",
                        "feed_name": "Calendar",
                    },
                    {
                        "summary": "Voluntary PD: Carolina Science Online Review (Option 1)",
                        "all_day": False,
                        "colour": "#8E8E8E",
                        "feed_name": "Staff",
                        "start_local": "2026-10-04T15:45:00-04:00",
                        "end_local": "2026-10-04T16:45:00-04:00",
                    },
                ],
            },
            {
                "date_iso": "2026-10-05",
                "day_of_month": 5,
                "day_of_week_short": "TUE",
                "month_short": "OCT",
                "is_today": False,
                "is_tomorrow": False,
                "events": [
                    {
                        "summary": "Week of Respect (WHS theme days)",
                        "all_day": True,
                        "colour": "#C2185B",
                        "feed_name": "Calendar",
                    },
                    {
                        "summary": "Day C",
                        "all_day": True,
                        "colour": "#C2185B",
                        "feed_name": "Calendar",
                    },
                    {
                        "summary": "ARC Core Training at Clifford",
                        "all_day": True,
                        "colour": "#8E8E8E",
                        "feed_name": "Staff",
                        "location": "Margaret C Clifford School",
                    },
                    {
                        "summary": "Scholastic Fall Bookfair Teacher Preview",
                        "all_day": False,
                        "colour": "#7CB342",
                        "feed_name": "Events",
                        "location": "Hill Media Center",
                        "start_local": "2026-10-05T11:00:00-04:00",
                        "end_local": "2026-10-05T13:00:00-04:00",
                    },
                    {
                        "summary": "Voluntary PD: Carolina Science Online Review (Option 2)",
                        "all_day": False,
                        "colour": "#8E8E8E",
                        "feed_name": "Staff",
                        "start_local": "2026-10-05T15:45:00-04:00",
                        "end_local": "2026-10-05T16:45:00-04:00",
                    },
                ],
            },
        ],
    }


def _github_star_count() -> dict[str, Any]:
    from datetime import UTC, datetime, timedelta

    today = datetime.now(UTC).date()
    history = []
    running = 1620
    bumps = [0, 1, 2, 0, 3, 4, 1, 2, 0, 5, 3, 1]
    for i in range(30):
        d = today - timedelta(days=29 - i)
        running += bumps[i % len(bumps)]
        history.append({"date": d.isoformat(), "total": running})
    return {
        "user": "dmellok",
        "total_stars": running,
        "total_repos": 24,
        "top": [
            {"name": "tesserae", "stars": 1432, "url": ""},
            {"name": "tesserae-widgets", "stars": 187, "url": ""},
            {"name": "vfd-dash", "stars": 64, "url": ""},
        ],
        "history": history,
    }


def _github_streak() -> dict[str, Any]:
    return {
        "user": "dmellok",
        "current_streak": 47,
        "longest_streak": 88,
        "today_count": 6,
        "year_total": 1840,
    }


def _github_pr_count() -> dict[str, Any]:
    return {
        "user": "dmellok",
        "yours": {"count": 4, "oldest_days": 3},
        "review": {"count": 3, "oldest_days": 9},
        "total": 7,
        "oldest_days": 9,
        "stale_days": 7,
    }


def _github_ci_status() -> dict[str, Any]:
    return {
        "state": "failing",
        "repos": [
            {"repo": "dmellok/tesserae", "worst": "failure", "workflow_count": 4},
            {"repo": "dmellok/tesserae-widgets", "worst": "success", "workflow_count": 2},
            {"repo": "dmellok/tesserae-widget-github", "worst": "success", "workflow_count": 1},
        ],
        "failing": ["dmellok/tesserae"],
        "running": [],
        "passing": ["dmellok/tesserae-widgets", "dmellok/tesserae-widget-github"],
        "total": 3,
        "errors": [],
    }


def _github_star_growth() -> dict[str, Any]:
    from datetime import UTC, datetime, timedelta

    today = datetime.now(UTC).date()
    series = []
    running = 1180
    seed = [0, 0, 1, 2, 3, 1, 4, 2, 5, 7]
    for i in range(90):
        d = today - timedelta(days=89 - i)
        running += seed[i % len(seed)] + (i // 25)
        series.append({"date": d.isoformat(), "total": running})
    return {
        "repo": "dmellok/tesserae",
        "total_stars": running,
        "series": series,
        "window_days": 90,
        "truncated": False,
    }


def _github_activity_heatmap() -> dict[str, Any]:
    from datetime import UTC, datetime, timedelta

    today = datetime.now(UTC)
    start = (today - timedelta(days=83)).date()
    while start.weekday() != 0:
        start -= timedelta(days=1)
    grid = []
    cursor = start
    end = today.date()
    seed = [0, 2, 1, 4, 6, 3, 0, 1, 2, 0, 5, 3, 8, 12, 1, 4, 0, 0, 6, 7]
    idx = 0
    while cursor <= end:
        week = []
        for _ in range(7):
            if cursor > end:
                break
            count = seed[idx % len(seed)]
            idx += 1
            week.append(
                {
                    "date": cursor.isoformat(),
                    "count": count,
                    "by_type": {"commits": max(0, count - 1), "prs": 1 if count > 3 else 0},
                    "level": min(4, count // 3),
                }
            )
            cursor += timedelta(days=1)
        grid.append(week)
    return {
        "user": "dmellok",
        "grid": grid,
        "totals": {"commits": 312, "prs": 41, "issues": 18, "releases": 6, "reviews": 27},
        "fetched": 404,
        "busiest": {"date": (today - timedelta(days=12)).date().isoformat(), "count": 12},
        "top_repos": [
            {"name": "dmellok/tesserae", "count": 188},
            {"name": "dmellok/tesserae-widgets", "count": 42},
            {"name": "dmellok/tesserae-widget-github", "count": 28},
        ],
    }


def _github_commit_cadence() -> dict[str, Any]:
    from datetime import UTC, datetime, timedelta

    today = datetime.now(UTC).date()
    bars = []
    seed = [
        3,
        5,
        8,
        2,
        6,
        0,
        0,
        4,
        7,
        10,
        5,
        2,
        0,
        0,
        8,
        12,
        6,
        4,
        9,
        3,
        0,
        0,
        5,
        11,
        7,
        4,
        8,
        1,
        0,
        0,
    ]
    for i in range(30):
        d = today - timedelta(days=29 - i)
        bars.append({"date": d.isoformat(), "count": seed[i]})
    last7 = sum(seed[-7:])
    last30 = sum(seed)
    peak_idx = max(range(30), key=lambda i: seed[i])
    busiest = bars[peak_idx]
    return {
        "repo": "dmellok/tesserae",
        "bars": bars,
        "last7": last7,
        "last30": last30,
        "weekly_avg": round(last30 / 4.3, 1),
        "busiest": busiest,
        "pending": False,
    }


def _devref_egress() -> dict[str, Any]:
    return {
        "scenario": "allowed",
        "url": "https://api.github.com/zen",
        "payload": "Approachable is better than simple.",
    }


def _weather_now() -> dict[str, Any]:
    return {
        "label": "Melbourne",
        "icon": "partly",
        "temp": 19,
        "cond": "Partly cloudy",
        "feels": 18,
        "metrics": [
            {"label": "Humidity", "icon": "humidity", "value": 62, "unit": "%"},
            {"label": "Wind", "icon": "wind", "value": 14, "unit": "km/h"},
            {"label": "Rain", "icon": "rainprob", "value": 20, "unit": "%"},
            {"label": "UV", "icon": "uv", "value": 3},
        ],
        "sun": {
            "rise": "07:12",
            "set": "17:38",
            "riseMin": 432,
            "setMin": 1058,
            "nowMin": 840,
        },
    }


def _gtfs() -> dict[str, Any]:
    # Canal St (A/C/E), the stop the widget was developed against. Route
    # colours are the MTA's own (data identity, not a design choice).
    def _a(
        minutes: int,
        route: str,
        headsign: str,
        time: str,
        live: bool,
        delay: int = 0,
        stop: str = "Canal St",
    ) -> dict[str, Any]:
        return {
            "trip_id": f"sample-{route}-{minutes}",
            "stop_id": "A34N",
            "stop_name": stop,
            "direction": "0" if minutes % 2 else "1",
            "minutes": minutes,
            "time": time,
            # Frozen gallery date matching "now": "13:26" at Canal St (EDT);
            # live clock-relative timestamps come from gtfs's demo: fixtures.
            "at": f"2026-10-01T{time}:00-04:00",
            "delay": delay,
            "route": route,
            "headsign": headsign,
            "mode": "subway",
            "color": "#0039A6",
            "text_color": "#FFFFFF",
            "live": live,
        }

    return {
        "stop": "Canal St",
        "label": "Canal St",
        "now": "13:26",
        "live": True,
        "feed_age_s": 35,
        "note": "",
        "arrivals": [
            _a(1, "C", "Euclid Av", "13:27", True),
            _a(4, "A", "Inwood-207 St", "13:30", True, delay=3),
            _a(7, "E", "World Trade Center", "13:33", True, delay=-2),
            _a(11, "C", "168 St", "13:37", True, delay=9),
            _a(15, "A", "Far Rockaway-Mott Av", "13:41", False),
            _a(19, "E", "Jamaica Center-Parsons/Archer", "13:45", True, delay=1),
        ],
    }


SAMPLES: dict[str, Any] = {
    "gtfs": _gtfs,
    "weather_now": _weather_now,
    "calendar_schedule": _calendar_schedule,
    "devref_egress": _devref_egress,
    "github_activity_heatmap": _github_activity_heatmap,
    "github_ci_status": _github_ci_status,
    "github_commit_cadence": _github_commit_cadence,
    "github_pr_count": _github_pr_count,
    "github_star_count": _github_star_count,
    "github_star_growth": _github_star_growth,
    "github_streak": _github_streak,
    "ha_battery": _ha_battery,
    "ha_camera": _ha_camera,
    "ha_dashboard": _ha_dashboard,
    "ha_climate": _ha_climate,
    "ha_energy": _ha_energy,
    "ha_entities": _ha_entities,
    "ha_history": _ha_history,
    "ha_lights": _ha_lights,
    "ha_locks": _ha_locks,
    "ha_media": _ha_media,
    "ha_sensor": _ha_sensor,
    "ha_todo": _ha_todo,
    "ha_zones": _ha_zones,
    "picture_gallery": _picture_gallery,
    "todo": _todo,
}


def get_sample(plugin_id: str) -> dict[str, Any] | None:
    """Return a deep-copied sample payload for ``plugin_id`` or None.

    Deep-copy so the cell hydration pipeline can mutate the dict
    (it sometimes adds ``_fetched_at``-style fields) without leaking
    between gallery rows."""
    builder = SAMPLES.get(plugin_id)
    if builder is None:
        return None
    payload: dict[str, Any] = copy.deepcopy(builder())
    return payload
