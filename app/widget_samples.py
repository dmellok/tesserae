"""Hand-written dummy payloads for the dev widget gallery.

The ``/_test/widgets`` gallery passes ``?sample=1`` through to
``/_test/render`` so a reviewer can scan every variant of every widget
without configuring HA, Spotify, or whatever upstream a given widget
talks to. In sample mode the composer asks get_sample(..., gallery=True)
before calling the widget's own fetch(). Webpage has no fetch payload,
so the single-widget route supplies its snippet as cell options.

Add a gallery fixture when a live fetch would leave the widget empty,
show an error or include personal data. Keep gallery-only examples
out of the editor's fallback data.

The payload shape must match the widget's ``fetch()`` return, same
keys, same nesting. If you change a widget's data contract, update
its sample too or the gallery will render a stale frame that masks
the regression.
"""

from __future__ import annotations

import base64
import copy
from pathlib import Path
from typing import Any
from urllib.parse import quote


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


def _picture_apod() -> dict[str, Any]:
    # Local artwork, explicitly credited as a sample, never as a NASA photo.
    eclipse = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 800">
      <defs>
        <radialGradient id="corona">
          <stop offset=".38" stop-color="#fff4ca"/>
          <stop offset=".42" stop-color="#ffa244"/>
          <stop offset=".54" stop-color="#a7432e"/>
          <stop offset=".75" stop-color="#362135"/>
          <stop offset="1" stop-color="#101425"/>
        </radialGradient>
      </defs>
      <rect width="1200" height="800" fill="#101425"/>
      <circle cx="600" cy="355" r="540" fill="url(#corona)"/>
      <circle cx="600" cy="355" r="222" fill="#fff4ca"/>
      <circle cx="597" cy="350" r="210" fill="#101425"/>
      <path stroke="#fff4ca" stroke-width="4" stroke-linecap="round"
            d="M117 256h0 M268 96h0 M965 167h0 M1073 439h0 M245 538h0 M921 597h0"/>
    </svg>"""
    return {
        "title": "Annular solar eclipse",
        "copyright": "Sample illustration",
        "alt": "A thin ring of sunlight around the Moon",
        "url": "data:image/svg+xml," + quote(eclipse),
    }


def _calendar_month() -> dict[str, Any]:
    """A public programme on a fixed six-week grid, independent of live feeds."""
    from datetime import date, timedelta

    today = date(2026, 10, 14)
    first = today.replace(day=1)
    start = first - timedelta(days=first.weekday())
    programme = {
        2: [("Open studio", 1)],
        4: [("Market", 3)],
        8: [("Choir", 5)],
        10: [("Seed swap", 3), ("Print fair", 1)],
        11: [("Market", 3)],
        14: [("Sketch club", 1), ("Jazz night", 5)],
        17: [("Film forum", 5)],
        18: [("Market", 3)],
        22: [("Choir", 5)],
        24: [("Plant sale", 3), ("Art walk", 1)],
        25: [("Market", 3)],
        30: [("Open studio", 1)],
    }
    days = []
    for offset in range(42):
        day = start + timedelta(days=offset)
        in_month = day.month == today.month
        events = [
            {
                "summary": title,
                "colour": f"var(--accent-{ink})",
                "start": day.isoformat(),
                "end": (day + timedelta(days=1)).isoformat(),
                "all_day": True,
                "location": "Arts centre",
                "continued": False,
            }
            for title, ink in programme.get(day.day, [])
            if in_month
        ]
        days.append(
            {
                "date": day.isoformat(),
                "day": day.day,
                "month": day.month,
                "in_month": in_month,
                "is_today": day == today,
                "events": events,
                "total": len(events),
                "extra": 0,
            }
        )
    return {
        "month": today.month,
        "year": today.year,
        "month_name": "October",
        "week_start": "monday",
        "rolling": False,
        "days": days,
    }


def _gallery_news(plugin_id: str) -> dict[str, Any]:
    """Keep live usernames and unpredictable headlines out of published shots."""
    from datetime import UTC, datetime, timedelta

    feeds: dict[str, list[tuple[str, int | None, int | None]]] = {
        "news_hacker_news": [
            ("Building a solar-powered weather station", 181, 32),
            ("How an e-paper display holds a picture", 65, 14),
            ("A debugger for tiny virtual machines", 92, 8),
            ("Show HN: A pocket tide clock", 48, 17),
            ("Indexing a million maps on a laptop", 120, 21),
            ("What changes when a screen has only six colours?", 39, 5),
        ],
        "news_rss": [
            ("The first shorebirds return to the estuary", None, None),
            ("A field guide to reading contour lines", None, None),
            ("After the rain, a desert in bloom", None, None),
            ("Mapping the night sky with a small telescope", None, None),
            ("How sand dunes move through winter", None, None),
            ("On the trail of the blue-banded bee", None, None),
        ],
        "news_reddit": [
            ("First harvest from my balcony garden!", 824, 46),
            ("What do you grow in afternoon shade?", 317, 88),
            ("Six months of turning lawn into a meadow", 286, 21),
            ("My lemon tree finally flowered", 172, 12),
            ("How do you keep basil going through winter?", 129, 37),
            ("Built a potting bench from old fence boards", 86, 9),
        ],
    }
    handles = ("mint_on_the_sill", "loamy", "cloverplot", "zestquest", "pestoPlease", "shedcraft")
    now = datetime.now(UTC)
    items: list[dict[str, Any]] = []
    for i, (title, score, comments) in enumerate(feeds[plugin_id]):
        when = now - timedelta(minutes=20 + 45 * i)
        item: dict[str, Any] = {"title": title, "url": f"https://notes.example/{i}"}
        if plugin_id == "news_rss":
            item["published"] = when.isoformat()
        elif plugin_id == "news_reddit":
            item.update(
                time=when.timestamp(),
                author=handles[i],
                score=score,
                comments=comments,
                is_self=True,
            )
        else:
            item.update(time=when.timestamp(), score=score, comments=comments)
        items.append(item)
    if plugin_id == "news_rss":
        return {"feed_title": "Field notes", "items": items}
    if plugin_id == "news_reddit":
        return {"subreddit": "gardening", "sort": "top", "posts": items}
    return {"feed": "top", "stories": items}


def webpage_sample_options() -> dict[str, str]:
    # Webpage takes cell options, not a fetch payload. Exercise the same
    # sandboxed snippet path as a pasted departure board, with no network.
    return {
        "source": "html",
        "html": """
        <style>
          body { background:#faf8ef; color:#172d37; font:600 4vw system-ui,sans-serif }
          header, article { display:flex; justify-content:space-between; align-items:center;
                            height:16.666vh; box-sizing:border-box; padding:0 5vw }
          header { background:#123f46; color:#faf8ef; font-size:5vw }
          small { font-size:2.6vw; font-weight:500 }
          article { border-bottom:.2vw solid #a7bbb4; font-variant-numeric:tabular-nums }
          b { color:#006458 }
        </style>
        <header>Ferry departures <small>Sample timetable</small></header>
        <article>North Pier <b>09:15</b></article>
        <article>Harbour Loop <b>09:30</b></article>
        <article>Island Wharf <b>09:45</b></article>
        <article>North Pier <b>10:00</b></article>
        <article>Harbour Loop <b>10:15</b></article>
        """,
    }


def _ha_dashboard() -> dict[str, Any]:
    # Matches ha_dashboard.server's frame shape. The frame is drawn here
    # rather than captured, since the gallery has no Home Assistant to open:
    # a light dashboard of tiles with the header already cropped away.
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
        draw.text((x + 16, y + 16), name, fill=(65, 65, 65), font_size=18)
        draw.text((x + 16, y + th // 2), value, fill=(33, 33, 33), font_size=28)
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
    return {
        "label": "Camera",
        "items": [
            {
                "name": "Coast lookout",
                "image_url": _GALLERY_SAMPLE_DATA_URL,
                "state": "streaming",
                "motion": False,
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
    # A single sensor selects the chart. Two or more select the summary
    # list, which leaves most of a large gallery cell unused.
    # fmt: off
    values = [
        18.4, 18.2, 18.0, 17.9, 17.8, 17.6, 17.3, 17.2, 17.1, 16.9, 16.8, 17.0,
        17.4, 18.2, 19.1, 19.6, 19.9, 20.1, 20.2, 20.4, 20.8, 21.1, 21.4, 21.5,
        21.6, 21.4, 21.3, 21.6, 21.8, 22.2, 22.4, 22.3, 22.1, 21.9, 21.7, 21.4,
        21.0, 20.8, 20.4, 20.1, 20.0, 19.9, 19.7, 19.4, 19.2, 19.0, 18.8, 18.6,
    ]
    # fmt: on
    title = "Studio temperature"
    return {
        "title": title,
        "hours": 24,
        "items": [
            {
                "name": title,
                "unit": "°C",
                "current": str(values[-1]),
                "values": values,
                "times": [f"{i // 2:02d}:{i % 2 * 30:02d}" for i in range(len(values))],
                "min": str(min(values)),
                "max": str(max(values)),
                "min_idx": values.index(min(values)),
                "max_idx": values.index(max(values)),
                "trend": "down",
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
        "name": "Studio speaker",
        "state": "playing",
        "source": "Local library",
        "title": "Across the Tide",
        "artist": "Sample Sessions",
        "album": "Shorelines",
        "art_url": _GALLERY_SAMPLE_DATA_URL,
        "media_duration": 248,
        "media_position": 92,
        "position_pct": 37.1,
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
        "label": "Trackers",
        "time": "14:32",
        "summary": {"home": 2, "away": 2, "total": 4},
        "items": [
            {
                "entity_id": f"device_tracker.demo_{i}",
                "name": name,
                "state": state,
                "entity_picture": "",
                "history": [state] * 24,
            }
            for i, (name, state) in enumerate(
                [
                    ("City bike", "home"),
                    ("Cargo bike", "Depot"),
                    ("Scooter", "home"),
                    ("Van", "not_home"),
                ]
            )
        ],
    }


def _ha_todo() -> dict[str, Any]:
    from datetime import date, timedelta

    items: list[dict[str, Any]] = [
        {
            "uid": str(i),
            "summary": name,
            "status": "completed" if i == 5 else "needs_action",
            "due": (date.today() + timedelta(days=i - 1)).isoformat() if i < 3 else None,
            "description": "",
        }
        for i, name in enumerate(["Oats", "Apples", "Bread", "Coffee", "Lemons", "Olive oil"])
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
            {"text": "Check seedlings", "completed_at": None},
            {"text": "Order compost", "completed_at": None},
            {"text": "Return books", "completed_at": None},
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


def _gallery_calendar(plugin_id: str) -> dict[str, Any]:
    from datetime import date, timedelta

    start = date(2026, 10, 12)
    programme = [
        [("Yoga", 9, 2)],
        [("Choir", 16, 2)],
        [("Sketch", 9, 2), ("Lunch", 12, 1), ("Ceramics", 14, 2), ("Jazz", 17, 2)],
        [("Film", 15, 2)],
        [("Walk", 10, 2)],
        [("Fair", 10, 4)],
        [("Talk", 13, 2)],
    ]
    days = []
    for i, sessions in enumerate(programme):
        day = start + timedelta(days=i)
        events = [
            {
                "summary": name,
                "location": "Arts centre",
                "all_day": False,
                "start": f"{day}T{hour:02}:00:00",
                "end": f"{day}T{hour + length:02}:00:00",
                "colour": f"var(--accent-{(1, 4, 5)[hour % 3]})",
            }
            for name, hour, length in sessions
        ]
        days.append(
            {
                "date": day.isoformat(),
                "day": day.day,
                "weekday": i,
                "is_today": i == 2,
                "events": events,
            }
        )
    if plugin_id == "calendar_day":
        return days[2]
    return {"start": days[0]["date"], "end": days[-1]["date"], "days": days}


def _gallery_weather(plugin_id: str) -> dict[str, Any]:
    if plugin_id == "weather_hourly":
        temps = [19, 20, 21, 22, 22, 21, 20, 19, 18, 17, 16, 16]
        icons = [
            "partly",
            "sun",
            "sun",
            "partly",
            "cloud",
            "rain",
            "cloud",
            "partly",
            "partly-night",
            "moon",
            "moon",
            "moon",
        ]
        return {
            "label": "Melbourne",
            "now": temps[0],
            "hi": max(temps),
            "lo": min(temps),
            "hoursArr": [{"t": f"{i + 11}:00", "icon": icon} for i, icon in enumerate(icons)],
            "temps": temps,
            "rain": [10, 5, 0, 10, 35, 65, 40, 25, 10, 5, 5, 0],
        }
    days = [
        {
            "day": day,
            "date": f"2026-10-{14 + i}",
            "today": i == 0,
            "hi": hi,
            "lo": lo,
            "icon": icon,
            "rain": rain,
        }
        for i, (day, hi, lo, icon, rain) in enumerate(
            [
                ("Wed", 22, 13, "partly", 20),
                ("Thu", 25, 15, "sun", 5),
                ("Fri", 18, 12, "rain", 80),
                ("Sat", 20, 10, "cloud", 35),
                ("Sun", 24, 14, "sun", 0),
            ]
        )
    ]
    return {"label": "Melbourne", "rangeHi": 25, "rangeLo": 10, "days": days}


def _gallery_automations() -> dict[str, Any]:
    rules = [
        {"eid": f"automation.demo_{i}", "name": name, "c7": count, "on": True}
        for i, (name, count) in enumerate(
            [("Path lights", 14), ("Air vent", 9), ("Plant lights", 7), ("Watering", 3)]
        )
    ]
    return {
        "window_days": 7,
        "total_1h": 2,
        "total_24h": 5,
        "total_7d": 33,
        "automations": rules,
        "most_fired": rules[0],
        "least_fired": rules[-1],
        "recent": [
            {**rule, "ago_s": seconds}
            for rule, seconds in zip(rules, [240, 1200, 4500, 9600], strict=True)
        ],
    }


# Gallery-only examples must never stand in for a failed live fetch.
_GALLERY_DATA: dict[str, dict[str, Any]] = {
    "clock_sunrise_sunset": {
        "label": "Melbourne",
        "tz": "Australia/Melbourne",
        "sunrise": "2026-10-14T06:34:00",
        "sunset": "2026-10-14T19:36:00",
        "daylight_seconds": 46920,
    },
    "device_battery": {
        "total_devices": 3,
        "devices": [
            {"name": "Studio", "pct": 84, "days_to_empty": 92, "seconds_ago": 120},
            {"name": "Hall", "pct": 53, "days_to_empty": 49, "seconds_ago": 630},
            {"name": "Workshop", "pct": 16, "days_to_empty": 12, "seconds_ago": 1800},
        ],
    },
    "tesserae_status": {
        "mode": "block",
        "dashboardName": "Studio",
        "show_time": True,
        "show_battery": True,
        "battery_pct": 82,
        "show_wifi": True,
        "wifi_label": "Strong",
        "show_temperature": True,
        "temperature_c": 21,
        "show_humidity": True,
        "humidity_pct": 48,
        "check_for_updates": False,
    },
    "news_wikipedia_otd": {
        "date": "20 July",
        "kind": "events",
        "items": [
            {"year": 1969, "text": "Apollo 11 lands on the Moon", "page": "Sea of Tranquility"},
            {"year": 1976, "text": "Viking 1 lands on Mars", "page": "Chryse Planitia"},
        ],
    },
    # Client clocks use the panel's current time. Countdown takes cell options.
    "clock_word": {},
    "clock_analog": {},
    "countdown_date": {},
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


def get_sample(plugin_id: str, *, gallery: bool = False) -> dict[str, Any] | None:
    """Return a deep-copied sample payload for ``plugin_id`` or None.

    Deep-copy so the cell hydration pipeline can mutate the dict
    (it sometimes adds ``_fetched_at``-style fields) without leaking
    between gallery rows."""
    # A live feed failure outside explicit sample mode must stay an error.
    if gallery and plugin_id in _GALLERY_DATA:
        return copy.deepcopy(_GALLERY_DATA[plugin_id])
    if gallery and plugin_id in ("calendar_day", "calendar_week"):
        return _gallery_calendar(plugin_id)
    if gallery and plugin_id in ("weather_forecast", "weather_hourly"):
        return _gallery_weather(plugin_id)
    if gallery and plugin_id == "ha_automation_history":
        return _gallery_automations()
    if gallery and plugin_id == "calendar_month":
        return _calendar_month()
    if gallery and plugin_id == "picture_apod":
        return _picture_apod()
    if gallery and plugin_id in ("news_hacker_news", "news_reddit", "news_rss"):
        return _gallery_news(plugin_id)
    builder = SAMPLES.get(plugin_id)
    if builder is None:
        return None
    payload: dict[str, Any] = copy.deepcopy(builder())
    # Use the tour assets for explicit gallery shots only. The editor sends
    # every sample in one response, and packaged installs omit docs/ entirely.
    if gallery and plugin_id in ("ha_camera", "ha_media"):
        name = "coast.jpg" if plugin_id == "ha_camera" else "cranes.jpg"
        photo = Path(__file__).resolve().parents[1] / "docs" / "screenshots" / "tour" / name
        if photo.is_file():
            url = "data:image/jpeg;base64," + base64.b64encode(photo.read_bytes()).decode("ascii")
            if plugin_id == "ha_camera":
                payload["items"][0]["image_url"] = url
            else:
                payload["art_url"] = url
    return payload
