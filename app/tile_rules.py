"""Evaluate "show when" rules on grid tiles, and re-render when they flip.

The models live in ``app.state.tile_rules``. This module answers three
questions:

* does a tile's rule set hold right now, for this display
  (``show_when_passes``)?
* what does a page's cell list look like once every rule is decided
  (``apply_to_cells``, called by ``composer._hydrate_page`` so ``/compose``,
  the server PNG render, live mode and every device fetch see the same
  thing)?
* which pages need a fresh frame because a rule's answer changed
  (``TileRuleRefresher``, driven by the scheduler tick and by Home
  Assistant state events)?

Home Assistant state comes from the scheduler's ``ConditionEvaluator`` cache
(``app.config["CONDITION_EVALUATOR"]``), which the scheduler polls every
tick and the HA event stream keeps current between ticks. Nothing here calls
HA per rule. An entity that can't be read (HA unreachable, entity missing,
attribute missing, non-numeric reading for above/below) makes its rule false,
is logged once, and never raises out of a render.

mypy --strict applies, see pyproject.toml.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, tzinfo
from typing import Any, Literal

from app.state.tile_rules import (
    DaysRule,
    DeviceRule,
    EntityRule,
    ShowWhen,
    TileContent,
    TimeRule,
    lenient_otherwise,
    lenient_show_when,
)

logger = logging.getLogger(__name__)

RulesMode = Literal["live", "show", "otherwise"]

# Cell fields that are "what the tile shows" rather than "where the box is".
# Replaced by ``otherwise`` (or cleared) when the rules don't hold.
_CONTENT_FIELDS = ("plugin", "options", "theme", "style", "font", "zoom")
# Belong to the main widget, so they don't carry over to the alternative.
_MAIN_ONLY_FIELDS = (
    "on_tap",
    "on_swipe",
    "on_slide",
    "update_on_change",
    "update_schedule",
    "dither",
)


@dataclass(frozen=True)
class RuleContext:
    """Everything a rule can look at. ``now`` is aware, in local time."""

    now: datetime
    device_id: str = ""
    ha_state: Callable[[str], dict[str, Any] | None] = lambda _eid: None
    ha_readable: bool = False


# -- log once ---------------------------------------------------------------

_logged: set[str] = set()
_logged_lock = threading.Lock()


def _log_once(key: str, message: str, *args: Any) -> None:
    with _logged_lock:
        if key in _logged:
            return
        if len(_logged) > 500:
            _logged.clear()
        _logged.add(key)
    logger.warning(message, *args)


# -- one rule ---------------------------------------------------------------


def _entity_passes(rule: EntityRule, ctx: RuleContext) -> bool:
    if not ctx.ha_readable:
        _log_once(
            f"ha-unreadable:{rule.entity_id}",
            "tile rules: Home Assistant can't be read; rules on %s count as false",
            rule.entity_id,
        )
        return False
    state = ctx.ha_state(rule.entity_id)
    if state is None:
        _log_once(
            f"missing:{rule.entity_id}",
            "tile rules: entity %s not found in Home Assistant; its rule counts as false",
            rule.entity_id,
        )
        return False
    if rule.attribute:
        attrs = state.get("attributes") or {}
        if not isinstance(attrs, dict) or rule.attribute not in attrs:
            _log_once(
                f"attr:{rule.entity_id}:{rule.attribute}",
                "tile rules: %s has no attribute %r; its rule counts as false",
                rule.entity_id,
                rule.attribute,
            )
            return False
        observed: Any = attrs[rule.attribute]
    else:
        observed = state.get("state")
    if observed is None:
        return False
    if rule.op in ("above", "below"):
        try:
            reading = float(observed)
            target = float(rule.value)
        except (TypeError, ValueError):
            return False
        return reading > target if rule.op == "above" else reading < target
    if isinstance(observed, bool):
        text = "true" if observed else "false"
    elif isinstance(observed, float) and observed.is_integer():
        text = str(int(observed))
    else:
        text = str(observed)
    same = text.strip().casefold() == str(rule.value).strip().casefold()
    return same if rule.op == "is" else not same


def in_time_window(hhmm: str, start: str, end: str) -> bool:
    """``start`` inclusive, ``end`` exclusive; start later than end crosses
    midnight (22:00 to 06:00)."""
    if start < end:
        return start <= hhmm < end
    return hhmm >= start or hhmm < end


def rule_passes(rule: Any, ctx: RuleContext) -> bool:
    """One rule's answer. Never raises: anything unexpected is false."""
    try:
        if isinstance(rule, EntityRule):
            return _entity_passes(rule, ctx)
        if isinstance(rule, TimeRule):
            return in_time_window(ctx.now.strftime("%H:%M"), rule.start, rule.end)
        if isinstance(rule, DaysRule):
            return ctx.now.weekday() in rule.days
        if isinstance(rule, DeviceRule):
            return bool(ctx.device_id) and ctx.device_id in rule.device_ids
    except Exception:
        logger.exception("tile rules: a rule failed to evaluate; it counts as false")
    return False


def show_when_passes(show_when: ShowWhen | None, ctx: RuleContext) -> bool:
    """The tile's answer: no rules is always shown."""
    if show_when is None or not show_when.rules:
        return True
    results = (rule_passes(rule, ctx) for rule in show_when.rules)
    return any(results) if show_when.match == "any" else all(results)


# -- context from the running app ---------------------------------------------


def _local_now(tz: tzinfo | None) -> datetime:
    return datetime.now(tz) if tz is not None else datetime.now().astimezone()


def context_from_app(app: Any, device_id: str = "", *, now: datetime | None = None) -> RuleContext:
    """A context reading the app's condition evaluator and timezone. Works
    with neither configured (tests, a bare app): HA then reads as
    unavailable and the clock as host-local."""
    config = getattr(app, "config", {}) or {}
    tz: tzinfo | None = None
    resolve_tz = config.get("RESOLVE_TIMEZONE")
    if callable(resolve_tz):
        try:
            tz = resolve_tz()
        except Exception:
            tz = None
    if now is None:
        local_now = _local_now(tz)
    elif tz is not None:
        local_now = now.astimezone(tz)
    else:
        local_now = now.astimezone()
    evaluator = config.get("CONDITION_EVALUATOR")
    if evaluator is None:
        return RuleContext(now=local_now, device_id=device_id)
    return RuleContext(
        now=local_now,
        device_id=device_id,
        ha_state=evaluator.ha_state,
        ha_readable=bool(evaluator.ha_readable()),
    )


def _cell_rules(cell: dict[str, Any]) -> ShowWhen | None:
    rules = lenient_show_when(cell.get("show_when"))
    return rules if isinstance(rules, ShowWhen) and rules.rules else None


def cells_need_ha(cells: Iterable[dict[str, Any]]) -> bool:
    return any((r := _cell_rules(c)) is not None and r.has_kind("entity") for c in cells)


# -- applying rules to a page's cells -------------------------------------------


def _with_content(cell: dict[str, Any], content: TileContent | None) -> dict[str, Any]:
    out = dict(cell)
    for key in _MAIN_ONLY_FIELDS:
        out.pop(key, None)
    out["update_on_change"] = False
    if content is None or not content.plugin:
        out.update(plugin=None, options={}, theme=None, style=None, font=None, zoom=1.0)
        out["rule_hidden"] = True
        out["rule_state"] = "hidden"
        return out
    out.update(
        plugin=content.plugin,
        options=dict(content.options),
        theme=content.theme,
        style=content.style,
        font=content.font,
        zoom=content.zoom,
    )
    out["rule_state"] = "otherwise"
    return out


def apply_to_cells(
    cells: list[dict[str, Any]], ctx: RuleContext, *, mode: RulesMode = "live"
) -> list[dict[str, Any]]:
    """The cell dicts a render draws, with every rule decided.

    ``mode`` is "live" for real renders; the editor preview may force
    "show" (every tile as if its rules hold) or "otherwise" (as if they
    don't). Cells without rules pass through untouched, so a page with no
    rules renders exactly as before."""
    out: list[dict[str, Any]] = []
    for cell in cells:
        if "show_when" not in cell and "otherwise" not in cell:
            out.append(cell)
            continue
        base = {k: v for k, v in cell.items() if k not in ("show_when", "otherwise")}
        rules = _cell_rules(cell)
        if rules is None:
            out.append(base)
            continue
        if mode == "show":
            passed = True
        elif mode == "otherwise":
            passed = False
        else:
            passed = show_when_passes(rules, ctx)
        if passed:
            out.append({**base, "rule_state": "shown"})
            continue
        otherwise = lenient_otherwise(cell.get("otherwise"))
        out.append(_with_content(base, otherwise if isinstance(otherwise, TileContent) else None))
    return out


def page_rules_signature(page: Any, ctx: RuleContext) -> str:
    """A short string that changes when any non-device rule on ``page``
    changes its answer. Empty for a page with no rules, so it can be added
    to cache keys without moving them for pages that don't use this."""
    parts: list[str] = []
    for cell in getattr(page, "cells", None) or []:
        rules = getattr(cell, "show_when", None)
        if not isinstance(rules, ShowWhen) or not rules.rules:
            continue
        bits = "".join(
            "-" if isinstance(r, DeviceRule) else ("1" if rule_passes(r, ctx) else "0")
            for r in rules.rules
        )
        parts.append(f"{cell.id}:{bits}")
    return ",".join(parts)


def page_has_device_rules(page: Any) -> bool:
    for cell in getattr(page, "cells", None) or []:
        rules = getattr(cell, "show_when", None)
        if isinstance(rules, ShowWhen) and rules.has_kind("device"):
            return True
    return False


def page_rule_plugins(page: Any) -> list[str]:
    """Widget ids a page can show only through ``otherwise``."""
    out: list[str] = []
    for cell in getattr(page, "cells", None) or []:
        other = getattr(cell, "otherwise", None)
        if isinstance(other, TileContent) and other.plugin:
            out.append(other.plugin)
    return out


# -- re-rendering when a rule flips -------------------------------------------


class TileRuleRefresher:
    """Sends a fresh frame to displays showing a page when one of its rules
    changes its answer.

    ``check`` works out every ruled page's ``page_rules_signature`` and hands
    the pages whose signature moved to ``refresh_pages`` (the scheduler's
    ``refresh_pages_for_update``, so only displays already showing the page
    get it, quiet hours and pauses apply, and an unchanged image is not sent
    again). The first look at a page only records it. The scheduler calls
    ``check`` every tick, which covers time and day boundaries and polled HA
    state; ``on_ha_state`` calls it a second after an event on an entity a
    rule watches, so a door opening doesn't wait for the tick."""

    _WATCH_TTL_S = 1.0

    def __init__(
        self,
        *,
        page_store: Any,
        context: Callable[[datetime | None], RuleContext],
        refresh_pages: Callable[[set[str], datetime | None, set[str] | None], object],
        debounce_s: float = 1.0,
    ) -> None:
        self._page_store = page_store
        self._context = context
        self._refresh_pages = refresh_pages
        self._debounce_s = debounce_s
        self._sigs: dict[str, str] = {}
        self._lock = threading.Lock()
        self._check_lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._watched: tuple[float, frozenset[str]] | None = None

    def _ruled_pages(self) -> list[Any]:
        try:
            pages = self._page_store.list_active()
        except Exception:
            return []
        return [
            p
            for p in pages
            if any(isinstance(getattr(c, "show_when", None), ShowWhen) for c in (p.cells or []))
        ]

    def watched_entities(self) -> frozenset[str]:
        checked = time.monotonic()
        with self._lock:
            cached = self._watched
            if cached is not None and checked - cached[0] < self._WATCH_TTL_S:
                return cached[1]
        watched = frozenset(
            eid
            for page in self._ruled_pages()
            for cell in page.cells
            if isinstance(cell.show_when, ShowWhen)
            for eid in cell.show_when.entity_ids()
        )
        with self._lock:
            self._watched = (checked, watched)
        return watched

    def has_ha_rules(self) -> bool:
        return bool(self.watched_entities())

    def check(self, now: datetime | None = None, paused: set[str] | None = None) -> set[str]:
        """Refresh pages whose rule answers changed; returns their ids."""
        with self._check_lock:
            ctx = self._context(now)
            changed: set[str] = set()
            seen: set[str] = set()
            for page in self._ruled_pages():
                seen.add(page.id)
                sig = page_rules_signature(page, ctx)
                before = self._sigs.get(page.id)
                self._sigs[page.id] = sig
                if before is not None and before != sig:
                    changed.add(page.id)
            for gone in set(self._sigs) - seen:
                self._sigs.pop(gone, None)
        if changed:
            logger.info("tile rules changed on page(s) %s; refreshing", ",".join(sorted(changed)))
            try:
                self._refresh_pages(changed, now, paused)
            except Exception:
                logger.exception("tile rules: refresh failed for %s", ",".join(sorted(changed)))
        return changed

    def on_ha_state(self, entity_id: str) -> None:
        """One HA state event. Cheap for entities no rule watches."""
        if entity_id not in self.watched_entities():
            return
        with self._lock:
            if self._timer is not None:
                return
            timer = threading.Timer(self._debounce_s, self._fire)
            timer.daemon = True
            self._timer = timer
        timer.start()

    def _fire(self) -> None:
        with self._lock:
            self._timer = None
        try:
            self.check()
        except Exception:
            logger.exception("tile rules: check after a Home Assistant event failed")

    def stop(self) -> None:
        with self._lock:
            timer, self._timer = self._timer, None
        if timer is not None:
            timer.cancel()
