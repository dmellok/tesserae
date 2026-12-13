"""The kept record of what an agent did here, and what was said either way.

:mod:`app.agent_activity` is live scaffolding: a ring of recent calls in
memory, gone at a restart. This is the other thing: every call an agent made,
every note the operator typed to it, and anything the agent chose to say about
what it was asked and what it was doing, appended to one file in the data
folder and read back for the Agent page's log and its numbers.

What it is not is a transcript of the conversation. That lives in the agent's
own client and never reaches this server: MCP carries tool calls, nothing
else. The operator's side is here only as the notes typed into the editor,
and the agent's side only as what it sends through the ``say`` tool, which
the handbook asks of it and nothing can make it do.

The file is JSON, a line an entry, newest last::

    {"t": 1765180000.0, "k": "step", "ep": "set_canvas", "label": "Write canvas",
     "kind": "build", "ok": true, "ms": 41, "target": "6 elements", "tok": 812,
     "name": "Kitchen", "url": "/pages/canvas/c/abc"}
    {"t": ..., "k": "say", "text": "Laying out the weather across the top.", "asked": "..."}
    {"t": ..., "k": "note", "text": "make the clock bigger"}

It is bounded: past ``_MAX_BYTES`` the older half is dropped. Entries group
into runs the way the live feed's do, by a gap of quiet, but worked out from
the times on reading, so a restart in the middle of a build does not split it.
"""

from __future__ import annotations

import contextlib
import json
import logging
import threading
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Past this the older half of the file is dropped. A call is about 200 bytes,
# so this is some ten thousand calls: months of ordinary use.
_MAX_BYTES: int = 2 * 1024 * 1024
# A gap this long between entries ends a run (the live feed's own figure).
RUN_GAP_S: float = 45.0
# What a note or a thing said may run to.
TEXT_MAX: int = 2000

_DAY_S: float = 86400.0


class AgentLog:
    """The file, and what has been read of it. One per app."""

    def __init__(self, path: Callable[[], Path]) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._entries: list[dict[str, Any]] | None = None

    def _load(self) -> list[dict[str, Any]]:
        if self._entries is None:
            found: list[dict[str, Any]] = []
            with contextlib.suppress(OSError):
                for line in self._path().read_text(encoding="utf-8").splitlines():
                    with contextlib.suppress(ValueError):
                        entry = json.loads(line)
                        if isinstance(entry, dict) and isinstance(entry.get("t"), (int, float)):
                            found.append(entry)
            self._entries = found
        return self._entries

    def write(self, entry: dict[str, Any]) -> None:
        """Append one entry. Never raises: the log is a record of the work,
        and failing to keep it must not fail the work."""
        entry = {"t": time.time(), **entry}
        line = json.dumps(entry, separators=(",", ":"), default=str)
        with self._lock:
            entries = self._load()
            entries.append(entry)
            try:
                path = self._path()
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as out:
                    out.write(line + "\n")
                if path.stat().st_size > _MAX_BYTES:
                    del entries[: len(entries) // 2]
                    text = "".join(
                        json.dumps(e, separators=(",", ":"), default=str) + "\n" for e in entries
                    )
                    tmp = path.with_suffix(".tmp")
                    tmp.write_text(text, encoding="utf-8")
                    tmp.replace(path)
            except OSError:
                logger.debug("the agent log could not be written", exc_info=True)

    def entries(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._load())

    def clear(self) -> None:
        with self._lock:
            self._entries = []
            with contextlib.suppress(OSError):
                self._path().unlink()


def runs(entries: list[dict[str, Any]], *, limit: int = 20) -> list[dict[str, Any]]:
    """The entries as runs, newest first: one uninterrupted burst of work
    each, with its lines folded for reading (the same call ten times running
    is one line that says so)."""
    groups: list[list[dict[str, Any]]] = []
    for entry in entries:
        if not groups or float(entry["t"]) - float(groups[-1][-1]["t"]) > RUN_GAP_S:
            groups.append([])
        groups[-1].append(entry)
    out: list[dict[str, Any]] = []
    for group in reversed(groups[-limit:] if limit else groups):
        steps = [e for e in group if e.get("k") == "step"]
        lines: list[dict[str, Any]] = []
        name, url, asked = "", "", ""
        for e in group:
            kind = e.get("k")
            if kind == "step":
                name = str(e.get("name") or name)
                url = str(e.get("url") or "") if e.get("name") else url
                what = " · ".join(str(x) for x in (e.get("target"), e.get("detail")) if x)
                last = lines[-1] if lines else None
                if (
                    last
                    and last["who"] == "step"
                    and last["label"] == e.get("label")
                    and last["ok"] == bool(e.get("ok"))
                ):
                    last["n"] += 1
                    last["what"] = what or last["what"]
                    continue
                lines.append(
                    {
                        "who": "step",
                        "t": e["t"],
                        "label": str(e.get("label") or e.get("ep") or "Call"),
                        "what": what,
                        "ok": bool(e.get("ok")),
                        "n": 1,
                    }
                )
            elif kind in ("say", "note"):
                asked = asked or str(e.get("asked") or "")
                lines.append(
                    {
                        "who": "agent" if kind == "say" else "you",
                        "t": e["t"],
                        "text": str(e.get("text") or ""),
                    }
                )
        out.append(
            {
                "start": group[0]["t"],
                "end": group[-1]["t"],
                "seconds": int(float(group[-1]["t"]) - float(group[0]["t"])),
                "name": name,
                "url": url,
                "asked": asked,
                "calls": len(steps),
                "errors": sum(1 for e in steps if not e.get("ok")),
                "tokens": sum(int(e.get("tok") or 0) for e in steps),
                "said": sum(1 for e in group if e.get("k") == "say"),
                "notes": sum(1 for e in group if e.get("k") == "note"),
                "lines": lines,
            }
        )
    return out


def _window(entries: list[dict[str, Any]]) -> dict[str, Any]:
    steps = [e for e in entries if e.get("k") == "step"]
    found = runs(entries, limit=0)
    built = {str(e.get("name")) for e in steps if e.get("kind") == "build" and e.get("name")}
    return {
        "runs": len(found),
        "calls": len(steps),
        "errors": sum(1 for e in steps if not e.get("ok")),
        "tokens": sum(int(e.get("tok") or 0) for e in steps),
        "seconds": sum(int(r["seconds"]) for r in found),
        "built": len(built),
        "notes": sum(1 for e in entries if e.get("k") == "note"),
    }


def stats(
    entries: list[dict[str, Any]], *, now: float | None = None, days: int = 14
) -> dict[str, Any]:
    """The numbers the Agent page shows: the last 7 and 30 days side by side,
    the calls made most, and how many calls each of the last ``days`` saw."""
    at = time.time() if now is None else now
    week = [e for e in entries if at - float(e["t"]) <= 7 * _DAY_S]
    month = [e for e in entries if at - float(e["t"]) <= 30 * _DAY_S]
    top = Counter(str(e.get("label") or e.get("ep")) for e in month if e.get("k") == "step")
    # Days by the server's own clock, today last.
    midnight = time.mktime((*time.localtime(at)[:3], 0, 0, 0, 0, 0, -1))
    per_day = [0] * days
    for e in entries:
        if e.get("k") != "step":
            continue
        back = int((midnight + _DAY_S - float(e["t"])) // _DAY_S)
        if 0 <= back < days:
            per_day[days - 1 - back] += 1
    return {
        "week": _window(week),
        "month": _window(month),
        "top": [{"label": label, "calls": n} for label, n in top.most_common(5)],
        "days": [
            {
                "day": time.strftime("%a %d", time.localtime(midnight - (days - 1 - i) * _DAY_S)),
                "calls": n,
            }
            for i, n in enumerate(per_day)
        ],
        "busiest": max(per_day) if per_day else 0,
        "since": entries[0]["t"] if entries else None,
    }
