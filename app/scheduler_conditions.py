"""Evaluator for ``Condition`` records on schedules + rotation steps.

HA state events keep the evaluator's cache current. Without an event
connection, the scheduler refreshes it once per tick (``refresh_ha_states``)
so conditions share one HA call. Time + sun resolvers are pure
local computations against the app's configured timezone and lat /
lon, so they don't need refreshing.

Each evaluate call returns one ``ConditionResult`` per condition so
the "Test conditions" button can show users exactly which condition
failed and what value was observed at evaluate-time.

mypy --strict applies, see pyproject.toml.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.state.conditions import Condition

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ConditionResult:
    """Per-condition outcome from ``evaluate`` so the editor's Test
    button can paint pass/fail rows with the actual observed value."""

    condition: Condition
    passed: bool
    observed: str  # human-readable: "binary_sensor.front_door = on",
    #             # "now=18:42, window=06:00-23:00", "elevation=-3.2"
    reason: str = ""


class ConditionEvaluator:
    """Resolves ``Condition`` records against three sources: HA entity
    states (cached + refreshed per tick), the app's configured wall
    clock, and locally-computed sun position.

    Thread-safe: the HA cache mutex protects refresh / read. Time +
    sun resolvers are stateless, so no locking needed there."""

    def __init__(
        self,
        *,
        ha_get_states: Any = None,  # callable returning list[{entity_id, state, last_changed}]
        timezone_provider: Any = None,  # callable returning ZoneInfo | None
        location_provider: Any = None,  # callable returning (lat, lon) | (None, None)
    ) -> None:
        self._ha_get_states = ha_get_states
        self._tz_provider = timezone_provider or (lambda: None)
        self._loc_provider = location_provider or (lambda: (None, None))
        self._ha_cache: dict[str, dict[str, Any]] = {}
        self._ha_cache_ts: float = 0.0
        # monotonic time of the last refresh_if_stale poll (0 = never).
        self._ha_attempt_ts: float = 0.0
        # False while neither REST nor the event stream has current state.
        self._ha_fresh = False
        self._ha_streaming = False
        self._ha_lock = threading.Lock()
        self._sun_cache: dict[
            tuple[date, float, float], tuple[datetime | None, datetime | None]
        ] = {}

    # -- HA state cache -------------------------------------------------

    def refresh_ha_states(self) -> bool:
        """Pull the full HA states snapshot into the in-process cache.

        Best-effort: if HA is unreachable we keep the previous snapshot
        and return False so the scheduler can decide whether to surface
        a warning. Per the design we fail-OPEN: any condition whose
        entity we can't observe evaluates to True so a HA outage
        doesn't pin every dashboard.

        An empty result (the closure returned []) is also treated as a
        "couldn't see HA right now" signal rather than overwriting the
        cache to empty. Without this guard, a closure-level exception
        swallow + the cache wipe means every condition fails open and
        every gated step fires. We only adopt the new snapshot when
        it carries at least one entity, OR when the cache itself was
        also empty (so the first successful sync still lands)."""
        with self._ha_lock:
            if self._ha_streaming:
                return self._ha_fresh
        if self._ha_get_states is None:
            return False
        try:
            states = list(self._ha_get_states())
        except Exception as err:
            logger.warning("HA state refresh failed: %s", err)
            with self._ha_lock:
                if not self._ha_streaming:
                    self._ha_fresh = False
                return self._ha_fresh
        new_cache = {s["entity_id"]: s for s in states if "entity_id" in s}
        with self._ha_lock:
            if self._ha_streaming:
                return self._ha_fresh
            if not new_cache and self._ha_cache:
                # Empty snapshot but we had data before; keep the
                # previous one so a transient HA blip doesn't fail-open
                # every condition.
                logger.warning(
                    "HA state refresh returned 0 entities; keeping previous cache "
                    "of %d entities to avoid fail-open avalanche.",
                    len(self._ha_cache),
                )
                self._ha_fresh = False
                return False
            self._ha_cache = new_cache
            self._ha_fresh = bool(new_cache)
        return True

    def receive_ha_snapshot(self, states: list[dict[str, Any]]) -> bool:
        """Adopt the authenticated event stream's initial/reconnect snapshot.

        An empty snapshot is not adopted, for the reason ``refresh_ha_states``
        gives: wiping the cache makes every condition fail open. The stream
        does not take over from REST polling either, so the next poll decides
        what is fresh. Returns whether the snapshot was adopted."""
        new_cache = {s["entity_id"]: s for s in states if "entity_id" in s}
        with self._ha_lock:
            if not new_cache:
                if self._ha_cache:
                    logger.warning(
                        "HA state events sent a snapshot of 0 entities; keeping the "
                        "previous cache of %d entities.",
                        len(self._ha_cache),
                    )
                self._ha_streaming = False
                return False
            self._ha_cache = new_cache
            self._ha_fresh = True
            self._ha_streaming = True
        return True

    def receive_ha_state(self, entity_id: str, state: dict[str, Any] | None) -> None:
        with self._ha_lock:
            if state is None:
                self._ha_cache.pop(entity_id, None)
            else:
                self._ha_cache[entity_id] = state

    def ha_stream_disconnected(self) -> None:
        """The event stream that was feeding the cache has gone. A stream that
        never took over (a connection that failed, an empty snapshot) changes
        nothing: REST polling was in charge throughout and its verdict on
        freshness stands."""
        with self._ha_lock:
            if not self._ha_streaming:
                return
            self._ha_streaming = False
            self._ha_fresh = False

    def ha_state(self, entity_id: str) -> dict[str, Any] | None:
        with self._ha_lock:
            return self._ha_cache.get(entity_id)

    def ha_readable(self) -> bool:
        """True while the cache holds current Home Assistant state (the last
        poll worked, or the event stream is feeding it)."""
        with self._ha_lock:
            return self._ha_fresh

    def refresh_if_stale(self, max_age_s: float = 30.0) -> None:
        """Poll Home Assistant when the cache isn't current and nobody has
        tried in the last ``max_age_s`` seconds. For a render that needs
        entity state before the scheduler's first tick; throttled by the
        attempt, not the success, so an unreachable HA costs one timeout per
        window rather than one per render."""
        now = time.monotonic()
        with self._ha_lock:
            if self._ha_fresh or self._ha_streaming:
                return
            if self._ha_attempt_ts and now - self._ha_attempt_ts < max_age_s:
                return
            self._ha_attempt_ts = now
        self.refresh_ha_states()

    # -- top-level evaluate --------------------------------------------

    def all_pass(self, conditions: list[Condition], *, when: datetime | None = None) -> bool:
        """Fast path: short-circuit on first failure. Used by the
        scheduler's hot loop where the per-condition detail isn't
        needed; the Test button uses ``evaluate`` for that."""
        if not conditions:
            return True
        return all(self._eval_one(cond, when=when).passed for cond in conditions)

    def evaluate(
        self, conditions: list[Condition], *, when: datetime | None = None
    ) -> list[ConditionResult]:
        """Full per-condition pass/fail with observed values. Used by
        the editor's Test button and by the running-state indicators."""
        return [self._eval_one(cond, when=when) for cond in conditions]

    # -- per-condition dispatch ----------------------------------------

    def _eval_one(self, cond: Condition, *, when: datetime | None) -> ConditionResult:
        try:
            if cond.is_ha_entity():
                return self._eval_ha(cond)
            if cond.is_time_window():
                return self._eval_time(cond, when=when)
            if cond.is_sun():
                return self._eval_sun(cond, when=when)
        except Exception as err:
            return ConditionResult(
                condition=cond,
                passed=not (
                    cond.is_ha_entity() and cond.if_unknown == "fail"
                ),  # fail-open unless the row says otherwise
                observed="evaluation error",
                reason=f"{type(err).__name__}: {err}",
            )
        return ConditionResult(
            condition=cond,
            passed=True,
            observed="unknown source_kind",
            reason="unhandled source_kind (fail-open)",
        )

    # -- HA entity resolver --------------------------------------------

    def _eval_ha(self, cond: Condition) -> ConditionResult:
        with self._ha_lock:
            state = self._ha_cache.get(cond.source_id)
            fresh = self._ha_fresh
        if cond.if_unknown == "fail":
            raw_state = str((state or {}).get("state", ""))
            if not fresh:
                why = "Home Assistant unreachable"
            elif state is None:
                why = "entity not found"
            elif raw_state in ("unavailable", "unknown", ""):
                why = f"state {raw_state}"
            else:
                why = ""
            if why:
                return ConditionResult(
                    condition=cond,
                    passed=False,
                    observed=f"{cond.source_id}: {why}",
                    reason=f"{why} (counts as not met)",
                )
        if state is None:
            # Unknown entity = fail-open. Logging the miss helps the
            # user notice a typo in the entity_id without breaking
            # their dashboards.
            return ConditionResult(
                condition=cond,
                passed=True,
                observed=f"{cond.source_id}: not in HA cache",
                reason="entity not found (fail-open)",
            )
        raw = state.get("state", "")
        op = cond.operator
        if op in {"==", "!="}:
            target = str(cond.value)
            cmp_eq = str(raw) == target
            passed = cmp_eq if op == "==" else not cmp_eq
            return ConditionResult(
                condition=cond,
                passed=passed,
                observed=f"{cond.source_id}={raw}",
            )
        if op == "in":
            values = {str(v) for v in (cond.value or [])}
            passed = str(raw) in values
            return ConditionResult(
                condition=cond,
                passed=passed,
                observed=f"{cond.source_id}={raw}, want in {sorted(values)}",
            )
        if op in {">", "<", ">=", "<="}:
            try:
                obs = float(raw)
            except (TypeError, ValueError):
                return ConditionResult(
                    condition=cond,
                    passed=True,  # non-numeric reading is fail-open for numeric ops
                    observed=f"{cond.source_id}={raw} (not numeric)",
                    reason="numeric operator on non-numeric state (fail-open)",
                )
            target_f = float(cond.value)
            passed = {
                ">": obs > target_f,
                "<": obs < target_f,
                ">=": obs >= target_f,
                "<=": obs <= target_f,
            }[op]
            return ConditionResult(
                condition=cond,
                passed=passed,
                observed=f"{cond.source_id}={obs:g} (want {op} {target_f:g})",
            )
        if op == "present_within_seconds":
            last_changed = state.get("last_changed") or state.get("last_updated")
            if not isinstance(last_changed, str):
                return ConditionResult(
                    condition=cond,
                    passed=True,
                    observed=f"{cond.source_id}: no last_changed",
                    reason="missing last_changed (fail-open)",
                )
            try:
                lc = datetime.fromisoformat(last_changed.replace("Z", "+00:00"))
            except ValueError:
                return ConditionResult(
                    condition=cond,
                    passed=True,
                    observed=f"{cond.source_id}: bad last_changed",
                    reason="unparseable last_changed (fail-open)",
                )
            age_s = max(0.0, (datetime.now(UTC) - lc).total_seconds())
            window = float(cond.value)
            return ConditionResult(
                condition=cond,
                passed=age_s <= window,
                observed=f"{cond.source_id} updated {age_s:.0f}s ago (limit {window:.0f}s)",
            )
        return ConditionResult(
            condition=cond,
            passed=True,
            observed=f"unknown operator {op}",
            reason="fail-open",
        )

    # -- time window resolver ------------------------------------------

    def _eval_time(self, cond: Condition, *, when: datetime | None) -> ConditionResult:
        tz = self._tz_provider() or ZoneInfo("UTC")
        ts = (when or datetime.now(UTC)).astimezone(tz)
        value = cond.value or {}
        start = str(value.get("start_local", "00:00"))
        end = str(value.get("end_local", "23:59"))
        dows = value.get("days_of_week") or []
        # Empty dows list means "every day", same convention the rest
        # of the model uses.
        if dows and ts.weekday() not in dows:
            return ConditionResult(
                condition=cond,
                passed=False,
                observed=f"weekday {ts.strftime('%a')} not in {dows}",
            )
        if not _in_window(ts.strftime("%H:%M"), start, end):
            return ConditionResult(
                condition=cond,
                passed=False,
                observed=f"now={ts.strftime('%H:%M')}, window={start}-{end}",
            )
        return ConditionResult(
            condition=cond,
            passed=True,
            observed=f"now={ts.strftime('%H:%M')}, window={start}-{end}",
        )

    # -- sun resolver --------------------------------------------------

    def _eval_sun(self, cond: Condition, *, when: datetime | None) -> ConditionResult:
        lat_raw, lon_raw = self._loc_provider()
        if lat_raw is None or lon_raw is None:
            return ConditionResult(
                condition=cond,
                passed=True,
                observed="lat/lon unset",
                reason="settings.app.latitude/longitude empty (fail-open)",
            )
        try:
            lat = float(lat_raw)
            lon = float(lon_raw)
        except (TypeError, ValueError):
            return ConditionResult(
                condition=cond,
                passed=True,
                observed=f"lat/lon unparseable ({lat_raw!r}, {lon_raw!r})",
                reason="settings malformed (fail-open)",
            )
        tz = self._tz_provider() or ZoneInfo("UTC")
        now_local = (when or datetime.now(UTC)).astimezone(tz)
        rise_utc, set_utc = self._sun_times(lat, lon, now_local.date())
        if rise_utc is None or set_utc is None:
            return ConditionResult(
                condition=cond,
                passed=True,
                observed="polar day/night (sun never crosses horizon)",
                reason="no sunrise/sunset on this date (fail-open)",
            )
        offset = int((cond.value or {}).get("offset_minutes", 0))
        rise_offset = rise_utc + timedelta(minutes=offset)
        set_offset = set_utc + timedelta(minutes=offset)
        now_utc = now_local.astimezone(UTC)
        op = cond.operator
        if op == "before_sunrise":
            passed = now_utc < rise_offset
            obs = f"now={_fmt(now_utc, tz)}, sunrise={_fmt(rise_offset, tz)}"
        elif op == "after_sunset":
            passed = now_utc > set_offset
            obs = f"now={_fmt(now_utc, tz)}, sunset={_fmt(set_offset, tz)}"
        elif op == "is_day":
            passed = rise_offset <= now_utc <= set_offset
            obs = f"now={_fmt(now_utc, tz)}, day {_fmt(rise_offset, tz)}-{_fmt(set_offset, tz)}"
        elif op == "is_night":
            passed = not (rise_offset <= now_utc <= set_offset)
            obs = f"now={_fmt(now_utc, tz)}, day {_fmt(rise_offset, tz)}-{_fmt(set_offset, tz)}"
        else:
            return ConditionResult(
                condition=cond,
                passed=True,
                observed=f"unknown sun operator {op}",
                reason="fail-open",
            )
        return ConditionResult(condition=cond, passed=passed, observed=obs)

    def _sun_times(
        self, lat: float, lon: float, day: date
    ) -> tuple[datetime | None, datetime | None]:
        key = (day, round(lat, 4), round(lon, 4))
        cached = self._sun_cache.get(key)
        if cached is not None:
            return cached
        result = _compute_sunrise_sunset(lat, lon, day)
        self._sun_cache[key] = result
        # Trim stale dates so a long-running process doesn't accumulate
        # a year of cached values.
        if len(self._sun_cache) > 14:
            cutoff = day - timedelta(days=2)
            self._sun_cache = {k: v for k, v in self._sun_cache.items() if k[0] >= cutoff}
        return result


# -- helpers -----------------------------------------------------------


def _in_window(hhmm: str, start: str, end: str) -> bool:
    """True iff ``hhmm`` is within the [start, end] wall-clock window,
    honouring wrap-around (start > end means overnight: 22:00 -> 06:00).
    Boundaries are inclusive on both sides for predictability at exact
    minute boundaries."""
    if start == end:
        return hhmm == start
    if start < end:
        return start <= hhmm <= end
    return hhmm >= start or hhmm <= end


def _fmt(dt: datetime, tz: ZoneInfo) -> str:
    """Compact local-time string for observed reasons."""
    return dt.astimezone(tz).strftime("%H:%M")


def safe_zoneinfo(name: str | None) -> ZoneInfo:
    """Parse an IANA zone string with a UTC fallback. Shared by the
    location_provider wiring + tests."""
    if not name:
        return ZoneInfo("UTC")
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        return ZoneInfo("UTC")


# -- sun geometry: NOAA-style approximation ----------------------------
#
# This is the standard "general solar position algorithm" boiled down
# to the bits we need: sunrise + sunset for a given date and location.
# Accuracy is within ~1 min for typical latitudes, which is fine for
# conditional scheduling (the use case is "show this dashboard after
# sunset", not "fire at the exact astronomical moment"). Reference:
# https://en.wikipedia.org/wiki/Sunrise_equation


def _compute_sunrise_sunset(
    lat: float, lon: float, day: date
) -> tuple[datetime | None, datetime | None]:
    # Julian date at 0h UTC on the given day.
    a = (14 - day.month) // 12
    y = day.year + 4800 - a
    m = day.month + 12 * a - 3
    jdn = day.day + (153 * m + 2) // 5 + 365 * y + y // 4 - y // 100 + y // 400 - 32045
    # Days since J2000.0 (corrected for longitude so noon stays solar)
    n = jdn - 2451545.0 + 0.0008 - lon / 360.0
    # Mean solar noon
    j_star = n
    # Solar mean anomaly (degrees)
    M = (357.5291 + 0.98560028 * j_star) % 360
    M_rad = math.radians(M)
    # Equation of the centre
    C = 1.9148 * math.sin(M_rad) + 0.02 * math.sin(2 * M_rad) + 0.0003 * math.sin(3 * M_rad)
    # Ecliptic longitude (degrees)
    lam = (M + C + 180 + 102.9372) % 360
    lam_rad = math.radians(lam)
    # Solar transit (Julian date)
    j_transit = 2451545.0 + j_star + 0.0053 * math.sin(M_rad) - 0.0069 * math.sin(2 * lam_rad)
    # Declination of the sun
    sin_decl = math.sin(lam_rad) * math.sin(math.radians(23.4397))
    decl = math.asin(sin_decl)
    # Hour angle for sunrise (using -0.83 degree apparent radius +
    # refraction adjustment, same as the Wikipedia formula).
    lat_rad = math.radians(lat)
    cos_omega = (math.sin(math.radians(-0.83)) - math.sin(lat_rad) * sin_decl) / (
        math.cos(lat_rad) * math.cos(decl)
    )
    if cos_omega < -1.0 or cos_omega > 1.0:
        return None, None
    omega_deg = math.degrees(math.acos(cos_omega))
    j_rise = j_transit - omega_deg / 360.0
    j_set = j_transit + omega_deg / 360.0
    return _julian_to_datetime(j_rise), _julian_to_datetime(j_set)


def _julian_to_datetime(j: float) -> datetime:
    # Julian date -> Unix timestamp -> UTC datetime
    unix_s = (j - 2440587.5) * 86400.0
    return datetime.fromtimestamp(unix_s, tz=UTC)
