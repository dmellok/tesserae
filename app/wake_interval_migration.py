"""Carry a dashboard's retired wake interval onto the displays (#629).

Until #629 a dashboard could set **Device wake-up interval**
(``Page.sleep_interval_s``, #144), and a sleeping display showing that
dashboard woke on it instead of on its own interval. The override is gone:
the interval is set on the display and nowhere else. Taking it away without
a word would change how often some displays wake, and a display that starts
waking more often is a flat battery nobody asked for. So this runs once, on
the first start after the upgrade.

The rule
--------

**No display wakes more often than it did before the upgrade.** For each
display the override reached, look at every dashboard it shows (the ones
bound to it, the members of the lineups on it, and the one on its glass
now) and work out how long it slept under each: the dashboard's interval
where it set one, clamped as it was then, and the display's own interval
where it did not. The display is given the **longest** of those.

* A display whose dashboards all asked for less than its own interval is
  only brought down to the longest of them when it is still on its kind's
  default. A display the operator gave an interval keeps it: it wakes less
  often than before, never more.
* A display the operator gave an interval is still raised when a dashboard
  on it asked for longer. Leaving it would have it wake more often than it
  did the day before, and that is the one thing this must not do.
* Where a dashboard was on several displays, each display is decided by
  itself. Where a display showed several dashboards, the longest wins, so
  the dashboards that asked for less are shown less fresh than they were;
  they are named in the notice.

Only displays the override reached are touched: the ones that ask the
server when to wake (REST ``/status``, TRMNL ``/api/display``, BLOOMIN8)
and a Fraimic frame on a regular interval. An MQTT, relay or push display
took its interval from its own config all along, and an always-on display
is not on the sleep grid, so both wake exactly as before with nothing done.

Nothing is destroyed
--------------------

``Page.sleep_interval_s`` stays in ``pages.json`` as it was, and what each
display was set to before is written to ``settings.app`` under
:data:`MARKER_KEY` with what it was given and why. That record is also what
makes a second run a no-op, and what the one-time notice on the Dashboards
page is drawn from.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from flask import Flask

logger = logging.getLogger(__name__)

#: Where the record lives in ``settings.app``.
MARKER_KEY = "page_wake_interval_migration"
RECORD_VERSION = 1

#: Why a display was, or was not, given a new interval.
RAISED = "raised"  # a dashboard on it slept longer than the display's own interval
LOWERED = "lowered"  # on the kind default, and every dashboard on it asked for less
KEPT = "kept"  # unchanged, though a dashboard on it had asked for less
FAILED = "failed"  # should have changed and the display's config refused it


def _interval(value: Any) -> int | None:
    """A stored interval as whole seconds, or None when it isn't one."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = int(value.strip())
        except ValueError:
            return None
    if not isinstance(value, int) or value <= 0:
        return None
    return value


def _target(app: Flask, device: Any, stored: dict[str, Any]) -> dict[str, Any] | None:
    """How ``device`` stores its wake interval, if the dashboard override
    ever reached it: ``{field, unit_s, default_s, lo, hi, choices, floor_s}``,
    all in seconds but ``field``. None for a display the override never
    applied to, which therefore wakes as it always did."""
    from app import fraimic, fraimic_wakes, trmnl_api
    from app.bloomin8_api import KIND_ID as BLOOMIN8_KIND
    from app.bloomin8_api import MIN_WAKE_S
    from app.device_service import awake_poll_interval_s
    from app.page_cadence import schema_bounds

    if device.kind_of is None:
        return None
    schema = device.config_schema or {}
    if fraimic.is_fraimic_device(device):
        mode = str(stored.get("wake_mode") or fraimic_wakes.MODE_INTERVAL)
        if mode != fraimic_wakes.MODE_INTERVAL:
            return None
        spec = schema.get("wake_interval_minutes") or {}
        return {
            "field": "wake_interval_minutes",
            "unit_s": 60,
            "default_s": (_interval(spec.get("default")) or 60) * 60,
            "lo": None,
            "hi": None,
            "choices": sorted(m * 60 for m in fraimic_wakes.INTERVALS),
            "floor_s": fraimic_wakes.PAGE_MIN_INTERVAL_S,
            "as_text": True,
        }
    if awake_poll_interval_s(stored) is not None:
        return None
    with app.app_context():
        is_trmnl = trmnl_api._is_trmnl_instance(device)
    lo, hi = schema_bounds(device)
    if is_trmnl and "refresh_rate_s" in schema:
        field, fallback, floor = "refresh_rate_s", 900, 0
    elif "sleep_interval_s" in schema and device.kind_of == BLOOMIN8_KIND:
        field, fallback, floor = "sleep_interval_s", 1800, MIN_WAKE_S
    elif "sleep_interval_s" in schema and device.transport == "rest":
        field, fallback, floor = "sleep_interval_s", 60, 0
    else:
        return None
    return {
        "field": field,
        "unit_s": 1,
        "default_s": _interval((schema.get(field) or {}).get("default")) or fallback,
        "lo": lo,
        "hi": hi,
        "choices": None,
        "floor_s": floor,
        "as_text": False,
    }


def _was_effective_s(target: dict[str, Any], page_interval_s: int) -> int:
    """How long the display really slept under a dashboard that set
    ``page_interval_s``: the clamp ``app.page_cadence`` applied, then the
    kind's own floor."""
    value: int = page_interval_s
    if target["lo"] is not None:
        value = max(value, target["lo"])
    if target["hi"] is not None:
        value = min(value, target["hi"])
    if target["unit_s"] == 60:
        value = round(value / 60) * 60
    return max(value, int(target["floor_s"]), 1)


def _representable(target: dict[str, Any], wanted_s: int) -> tuple[int, bool]:
    """The interval the display can actually be set to for ``wanted_s``, and
    whether it falls short of it (the display would wake more often than it
    did). A kind with a fixed list takes the first entry that is long
    enough; only a wish past the end of the list falls short."""
    choices = target["choices"]
    if not choices:
        return wanted_s, False
    for choice in choices:
        if choice >= wanted_s:
            return choice, False
    return choices[-1], True


def _pages_shown(app: Flask, device_id: str, pages: dict[str, Any]) -> list[Any]:
    """Every dashboard ``device_id`` shows: bound to it, a member of an
    enabled lineup on it, or on its glass now. An archived dashboard counts
    only when it is the one on the glass."""
    from app.bundle import deck_page_ids
    from app.page_cadence import displayed_page_id

    ids: list[str] = [p.id for p in pages.values() if device_id in (p.device_ids or [])]
    deck_store = app.config.get("DECK_STORE")
    if deck_store is not None:
        try:
            for deck in deck_store.for_device(device_id):
                ids.extend(deck_page_ids(deck))
        except Exception:
            logger.exception("wake interval migration: reading lineups for %s failed", device_id)
    on_glass: str | None = None
    try:
        with app.app_context():
            on_glass = displayed_page_id(device_id)
    except Exception:
        logger.exception("wake interval migration: reading the frame of %s failed", device_id)
    if on_glass:
        ids.append(on_glass)
    out = []
    for page_id in dict.fromkeys(ids):
        page = pages.get(page_id)
        if page is None:
            continue
        if getattr(page, "archived", False) and page_id != on_glass:
            continue
        out.append(page)
    return out


def _decide(device: Any, target: dict[str, Any], stored: dict[str, Any], shown: list[Any]) -> Any:
    """What to do with one display, or None when no dashboard on it set an
    interval. See the module docstring for the rule."""
    raw_previous = stored.get(target["field"])
    current_stored = _interval(raw_previous)
    current_s = current_stored * target["unit_s"] if current_stored else target["default_s"]
    on_default = current_stored is None or current_s == target["default_s"]

    declared = [(p, _interval(getattr(p, "sleep_interval_s", None))) for p in shown]
    setters = [(p, s) for p, s in declared if s is not None]
    if not setters:
        return None
    slept = {p.id: _was_effective_s(target, s) for p, s in setters}
    plain = [p for p, s in declared if s is None]
    # A dashboard that set nothing left the display on its own interval.
    longest = max([*slept.values(), *([current_s] if plain else [])])

    def names(only: Any) -> list[dict[str, Any]]:
        return [
            {"id": p.id, "name": p.name, "interval_s": s, "slept_s": slept[p.id]}
            for p, s in setters
            if only(slept[p.id])
        ]

    entry: dict[str, Any] = {
        "id": device.id,
        "name": device.display_name,
        "field": target["field"],
        "unit_s": target["unit_s"],
        "previous": raw_previous,
        "from_s": current_s,
        "was_default": on_default,
        "to_s": current_s,
        "dashboards": [],
        "less_fresh": [],
        "short": False,
    }
    if longest > current_s:
        to_s, short = _representable(target, longest)
        if to_s > current_s:
            entry.update(action=RAISED, to_s=to_s, short=short)
        else:
            # The kind's longest setting is what it is already on.
            entry.update(action=KEPT, short=short)
    elif longest < current_s and on_default:
        to_s, _short = _representable(target, longest)
        # A list's next entry up can be the default itself: nothing to do.
        entry.update(action=LOWERED if to_s < current_s else KEPT, to_s=min(to_s, current_s))
    else:
        entry.update(action=KEPT)
    final = entry["to_s"]
    if entry["action"] != KEPT or entry["short"]:
        # The dashboards the display's interval now comes from.
        entry["dashboards"] = names(lambda s: s == longest)
    named = {d["id"] for d in entry["dashboards"]}
    entry["less_fresh"] = [d for d in names(lambda s: s < final) if d["id"] not in named]
    if entry["action"] == KEPT and not entry["less_fresh"] and not entry["short"]:
        # On the same interval as before and nothing lost: not worth a line.
        return None
    return entry


def plan(app: Flask) -> dict[str, Any]:
    """The record :func:`run` would write, without writing anything."""
    page_store = app.config.get("PAGE_STORE")
    registry = app.config.get("DEVICE_REGISTRY")
    settings = app.config["SETTINGS_STORE"]
    pages = {p.id: p for p in (page_store.list() if page_store is not None else [])}
    dashboards = [
        {"id": p.id, "name": p.name, "interval_s": s, "device_ids": list(p.device_ids or [])}
        for p in pages.values()
        if (s := _interval(getattr(p, "sleep_interval_s", None))) is not None
    ]
    record: dict[str, Any] = {
        "version": RECORD_VERSION,
        "at": datetime.now(UTC).isoformat(),
        "dashboards": dashboards,
        "devices": [],
        "notice_dismissed": False,
    }
    if not dashboards or registry is None:
        return record
    section = settings.get_section("devices") or {}
    for device in sorted(registry.devices.values(), key=lambda d: str(d.id)):
        raw = section.get(device.id) if isinstance(section, dict) else None
        stored = dict(raw) if isinstance(raw, dict) else {}
        try:
            target = _target(app, device, stored)
            if target is None:
                continue
            entry = _decide(device, target, stored, _pages_shown(app, device.id, pages))
        except Exception:
            logger.exception("wake interval migration: deciding for %s failed", device.id)
            continue
        if entry is not None:
            entry["as_text"] = target["as_text"]
            record["devices"].append(entry)
    return record


def run(app: Flask) -> dict[str, Any] | None:
    """Run the migration if it has not run on this install. Returns the
    record it wrote, or None when there was nothing to do (already run, or
    no dashboard ever set an interval, in which case nothing is written and
    a later run costs one read of the page store)."""
    settings = app.config.get("SETTINGS_STORE")
    if settings is None:
        return None
    try:
        if isinstance((settings.get_section("app") or {}).get(MARKER_KEY), dict):
            return None
        record = plan(app)
    except Exception:
        logger.exception("wake interval migration: planning failed; nothing was changed")
        return None
    if not record["dashboards"]:
        return None

    from app.ha_hooks import _set_device_config

    for entry in record["devices"]:
        as_text = entry.pop("as_text", False)
        if entry["action"] not in (RAISED, LOWERED):
            continue
        value: Any = entry["to_s"] // entry["unit_s"]
        try:
            problem = _set_device_config(
                app, entry["id"], {entry["field"]: str(value) if as_text else value}
            )
        except Exception as exc:
            logger.exception("wake interval migration: setting %s failed", entry["id"])
            problem = f"{type(exc).__name__}: {exc}"
        if problem:
            entry.update(action=FAILED, error=str(problem)[:240], wanted_s=entry["to_s"])
            entry["to_s"] = entry["from_s"]
    # Written after the displays, so a crash part-way runs again: a display
    # already raised is then simply on the interval the rule gives it.
    settings.patch_section("app", {MARKER_KEY: record})
    _log(record)
    return record


def _log(record: dict[str, Any]) -> None:
    logger.warning(
        "wake interval migration (#629): %d dashboard(s) set a Device wake-up interval, "
        "which is now set on the display only. See the notice on the Dashboards page.",
        len(record["dashboards"]),
    )
    for entry in record["devices"]:
        who = ", ".join(d["name"] for d in entry["dashboards"]) or "its dashboards"
        if entry["action"] in (RAISED, LOWERED):
            logger.warning(
                "wake interval migration: %s now wakes every %ss (was %ss%s), as under %s",
                entry["id"],
                entry["to_s"],
                entry["from_s"],
                ", the default" if entry["was_default"] else ", set by you",
                who,
            )
        elif entry["action"] == FAILED:
            logger.warning(
                "wake interval migration: %s could not be set to %ss (%s); it stays on %ss "
                "and may wake more often than before",
                entry["id"],
                entry.get("wanted_s"),
                entry.get("error"),
                entry["from_s"],
            )
        if entry["short"]:
            logger.warning(
                "wake interval migration: %s cannot sleep as long as %s asked; "
                "it may wake more often than before",
                entry["id"],
                who,
            )
        if entry["less_fresh"]:
            logger.warning(
                "wake interval migration: %s stays on %ss; shorter intervals asked by %s "
                "are not carried over",
                entry["id"],
                entry["to_s"],
                ", ".join(d["name"] for d in entry["less_fresh"]),
            )


# -- the one-time notice --------------------------------------------------------


def _every(seconds: int) -> str:
    """``every 5 min`` / ``every 6 h`` / ``every day``, for the notice."""
    if seconds % 86400 == 0:
        n = seconds // 86400
        return "every day" if n == 1 else f"every {n} days"
    if seconds % 3600 == 0:
        n = seconds // 3600
        return "every hour" if n == 1 else f"every {n} h"
    if seconds % 60 == 0:
        return f"every {seconds // 60} min"
    return f"every {seconds} s"


def notice(app: Flask) -> dict[str, Any] | None:
    """What the Dashboards page says once after the migration: the record,
    with each interval in words and each display's settings link. None when
    it never ran or the notice was dismissed."""
    from flask import url_for

    settings = app.config.get("SETTINGS_STORE")
    try:
        record = (settings.get_section("app") or {}).get(MARKER_KEY) if settings else None
    except Exception:
        return None
    if not isinstance(record, dict) or record.get("notice_dismissed"):
        return None
    registry = app.config.get("DEVICE_REGISTRY")
    rows = []
    for entry in record.get("devices") or []:
        device = registry.get(entry["id"]) if registry is not None else None
        rows.append(
            {
                **entry,
                "name": device.display_name if device is not None else entry.get("name"),
                "from_text": _every(int(entry["from_s"])),
                "to_text": _every(int(entry["to_s"])),
                "wanted_text": _every(int(entry["wanted_s"])) if entry.get("wanted_s") else "",
                "dashboard_names": [d["name"] for d in entry.get("dashboards") or []],
                "less_fresh_names": [
                    f"{d['name']} ({_every(int(d['slept_s']))})"
                    for d in entry.get("less_fresh") or []
                ],
                "url": url_for("auth.device_page", instance_id=entry["id"]) + "#timing"
                if device is not None
                else "",
            }
        )
    return {
        "dashboards": [
            {**d, "text": _every(int(d["interval_s"]))} for d in record.get("dashboards") or []
        ],
        "devices": rows,
    }


def dismiss_notice(app: Flask) -> None:
    """Stop showing the notice. The record itself stays."""
    settings = app.config["SETTINGS_STORE"]
    record = (settings.get_section("app") or {}).get(MARKER_KEY)
    if isinstance(record, dict):
        settings.patch_section("app", {MARKER_KEY: {**record, "notice_dismissed": True}})
