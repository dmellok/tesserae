"""Which dashboards of a lineup can ever show.

A lineup that shows its dashboards in turn starts over with the first each
day, so those whose turn comes after its window ends never show
(:func:`out_of_time`; mirrored by ``outOfTime`` in static/lineups_render.js).

A priority lineup ("shows the first one whose conditions pass") walks its
dashboards in order and sends the first whose conditions pass
(``Scheduler._pick_eligible_step``). A dashboard whose conditions always pass
while the lineup runs therefore hides every dashboard after it.

"Always passes" is kept conservative, so nothing is flagged that could show:
no conditions at all, or only time windows that cover every minute of the
lineup's own window on every day it runs. Home Assistant and sun conditions
never count. Mirrored by ``alwaysPasses`` in static/lineups_render.js (the
lineup editor's unsaved order); change both together.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from typing import Any

DAY_MIN = 24 * 60


def _minutes(hhmm: Any) -> int:
    h, m = str(hhmm).split(":")
    return int(h) * 60 + int(m)


def _in_window(m: int, start: int, end: int) -> bool:
    """``ConditionEvaluator``'s time window: inclusive, wrapping past midnight."""
    if start == end:
        return m == start
    if start < end:
        return start <= m <= end
    return m >= start or m <= end


def _field(cond: Any, name: str) -> Any:
    return cond.get(name) if isinstance(cond, dict) else getattr(cond, name, None)


def _covers(cond: Any, start: str | None, end: str | None, days: Iterable[int]) -> bool:
    """True when ``cond`` is a time window that passes at every minute the
    lineup runs. A cycle lineup runs from ``start`` to ``end`` (``None`` or
    ``24:00``: until midnight; ``end`` before ``start``: overnight, the part
    after midnight belonging to the day it started) on ``days``."""
    value = _field(cond, "value")
    if _field(cond, "source_kind") != "time_window" or not isinstance(value, dict):
        return False
    try:
        s = _minutes(value.get("start_local", "00:00"))
        e = _minutes(value.get("end_local", "23:59"))
        a = _minutes(start or "00:00")
        b = DAY_MIN - 1 if end in (None, "", "24:00") else _minutes(end)
        cond_days = {int(x) for x in value.get("days_of_week") or range(7)}
    except (TypeError, ValueError):
        return False
    # The end minute counts as running (the stricter reading); an end equal to
    # the start is read as a whole day.
    stop = b + 1 if b > a else (a + DAY_MIN if b == a else b + DAY_MIN + 1)
    for day in set(days) or set(range(7)):
        for t in range(a, stop):
            if (day + t // DAY_MIN) % 7 not in cond_days:
                return False
            if not _in_window(t % DAY_MIN, s, e):
                return False
    return True


def always_passes(
    conditions: Sequence[Any], start: str | None, end: str | None, days: Iterable[int]
) -> bool:
    """Whether a dashboard with ``conditions`` passes whenever its lineup runs."""
    days = tuple(days)
    return all(_covers(c, start, end, days) for c in conditions)


def blockers(always: Sequence[bool]) -> list[int]:
    """For each dashboard of a priority lineup, the index of the earlier one
    that always wins first (``-1``: it can show). ``always`` is
    ``always_passes`` per dashboard, in order."""
    first = next((i for i, a in enumerate(always) if a), -1)
    return [first if first >= 0 and i > first else -1 for i in range(len(always))]


def out_of_time(
    minutes: Sequence[int], window: int, conditions: Sequence[Collection[str]]
) -> list[bool]:
    """For each dashboard of a lineup shown in turn, whether its turn comes only
    after the lineup's ``window`` (in minutes) has ended. ``minutes`` is how long
    each stays up, ``conditions`` what each needs (none when it always passes).

    A dashboard whose conditions fail gives its turn to the next that passes, so
    a late one may still show, unless one before it needs nothing the late one
    doesn't: then whenever the late one could show, the earlier one does."""
    starts = [sum(minutes[:i]) for i in range(len(minutes))]
    last = max((i for i, start in enumerate(starts) if start < window), default=0)
    needs = [set(c) for c in conditions]
    return [
        start >= window and any(needs[k] <= needs[i] for k in range(last, i))
        for i, start in enumerate(starts)
    ]
