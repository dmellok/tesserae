"""Native screens: a source's value turned into what a glass can show.

A source may carry ``"convert"``: one step or a list of steps, done in order
to the value after its ``field`` and the source's own changes (``percent_of``,
``on_state`` and the rest) and before ``count`` and ``rows``. A plain string
step is short for ``{"time": "<pattern>"}``::

    "convert": [{"filter": {"field": "direction_name", "equals": "City"}},
                {"sort": "scheduled"}, {"limit": 3},
                {"fields": {"due": {"field": "scheduled", "convert": "H:mm"}}}]

Nothing here raises on a value. Null in is null out, and a step that cannot
do what it says to a value (a time that is not one, a word to scale) gives
null for that value, so the glass shows the node's ``data`` default. What is
wrong with the steps themselves is said by ``problems`` for the scene
warnings.

Pure functions: no Flask. The server's zone is handed in (None is the
system's own), and so is the moment that is "now", for the tests.
"""

from __future__ import annotations

import difflib
import math
import re
import time
from datetime import datetime, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

# -- times ---------------------------------------------------------------------

_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

# day.js tokens, longest first, and [literal] text.
_TOKEN = re.compile(r"\[([^\]]*)\]|YYYY|YY|MMMM|MMM|MM|M|DD|D|dddd|ddd|HH|H|hh|h|mm|m|ss|s|A|a")
_ISO_START = re.compile(r"^\d{4}-\d{2}-\d{2}")


def _zone_named(name: Any) -> tzinfo | None:
    if not isinstance(name, str) or not name:
        return None
    try:
        return ZoneInfo(name)
    except (ValueError, KeyError, OSError):
        return None


def instant(value: Any, zone: tzinfo | None = None) -> float | None:
    """A time as seconds since the epoch: ISO 8601 text (with a "Z" or an
    offset; without one it is read in `zone`, None being the system's), or a
    number in seconds or (past 1e11) milliseconds. None for anything else."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            return None
        return float(value) / 1000.0 if abs(value) > 1e11 else float(value)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if re.fullmatch(r"-?\d+(\.\d+)?", text):
        return instant(float(text))
    if not _ISO_START.match(text):
        return None
    try:
        at = datetime.fromisoformat(text.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        return None
    if at.tzinfo is None and zone is not None:
        at = at.replace(tzinfo=zone)
    return at.timestamp()  # a naive time with no zone is the system's


def _local(at: float, zone: tzinfo | None) -> datetime:
    return datetime.fromtimestamp(at, zone) if zone is not None else datetime.fromtimestamp(at)


def format_time(at: float, pattern: str, zone: tzinfo | None) -> str:
    """An instant written by a day.js pattern in a zone (None: the system's)."""
    when = _local(at, zone)
    hour12 = when.hour % 12 or 12

    def one(match: re.Match[str]) -> str:
        if match.group(1) is not None:
            return match.group(1)
        token = match.group(0)
        return {
            "YYYY": f"{when.year:04d}",
            "YY": f"{when.year % 100:02d}",
            "MMMM": _MONTHS[when.month - 1],
            "MMM": _MONTHS[when.month - 1][:3],
            "MM": f"{when.month:02d}",
            "M": str(when.month),
            "DD": f"{when.day:02d}",
            "D": str(when.day),
            "dddd": _DAYS[when.weekday()],
            "ddd": _DAYS[when.weekday()][:3],
            "HH": f"{when.hour:02d}",
            "H": str(when.hour),
            "hh": f"{hour12:02d}",
            "h": str(hour12),
            "mm": f"{when.minute:02d}",
            "m": str(when.minute),
            "ss": f"{when.second:02d}",
            "s": str(when.second),
            "A": "AM" if when.hour < 12 else "PM",
            "a": "am" if when.hour < 12 else "pm",
        }[token]

    return _TOKEN.sub(one, pattern)


def _pattern_problem(pattern: Any) -> str | None:
    if not isinstance(pattern, str) or not pattern:
        return 'a time pattern is text, such as "H:mm"'
    if pattern.count("[") != pattern.count("]"):
        return f'bad time pattern "{pattern}": a [ without its ]'
    if not any(m.group(1) is None for m in _TOKEN.finditer(pattern)):
        return f'bad time pattern "{pattern}": it has no date or time in it (H, mm, D, MMM ...)'
    return None


# -- numbers -------------------------------------------------------------------


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    if isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
        return number if math.isfinite(number) else None
    return None


def _tidy(number: float) -> int | float:
    """A whole result as a whole number, so 2048 B is 2 KB and not 2.0."""
    return int(number) if number.is_integer() and abs(number) < 1e15 else number


# Each pair, as a multiplier or (for temperatures) a function.
_UNITS: dict[str, Any] = {
    "lb>kg": 0.45359237,
    "kg>lb": 1 / 0.45359237,
    "oz>g": 28.349523125,
    "g>oz": 1 / 28.349523125,
    "F>C": lambda f: (f - 32) * 5 / 9,
    "C>F": lambda c: c * 9 / 5 + 32,
    "K>C": lambda k: k - 273.15,
    "C>K": lambda c: c + 273.15,
    "W>kW": 0.001,
    "kW>W": 1000.0,
    "Wh>kWh": 0.001,
    "kWh>Wh": 1000.0,
    "B>KB": 1e-3,
    "B>MB": 1e-6,
    "B>GB": 1e-9,
    "KB>MB": 1e-3,
    "MB>GB": 1e-3,
    "B>KiB": 1 / 1024,
    "B>MiB": 1 / 1024**2,
    "B>GiB": 1 / 1024**3,
    "mi>km": 1.609344,
    "km>mi": 1 / 1.609344,
    "m>ft": 1 / 0.3048,
    "ft>m": 0.3048,
    "cm>in": 1 / 2.54,
    "in>cm": 2.54,
    "mm>in": 1 / 25.4,
    "in>mm": 25.4,
    "km/h>mph": 1 / 1.609344,
    "mph>km/h": 1.609344,
    "m/s>km/h": 3.6,
    "km/h>m/s": 1 / 3.6,
    "hPa>inHg": 1 / 33.8638866667,
    "inHg>hPa": 33.8638866667,
    "l>gal": 1 / 3.785411784,
    "gal>l": 3.785411784,
    "s>min": 1 / 60,
    "min>s": 60.0,
    "s>h": 1 / 3600,
    "h>s": 3600.0,
    "ms>s": 0.001,
    "s>ms": 1000.0,
}


def _duration(seconds: float, form: str) -> str:
    sign = "-" if seconds < 0 else ""
    total = int(abs(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if form == "m:ss":
        return f"{sign}{total // 60}:{secs:02d}"
    if form == "h:mm:ss":
        return f"{sign}{hours}:{minutes:02d}:{secs:02d}"
    if form == "h:mm":
        return f"{sign}{hours}:{minutes:02d}"
    # words
    if total < 60:
        return f"{sign}{total} s"
    parts = ([f"{hours} h"] if hours else []) + ([f"{minutes} min"] if minutes or not hours else [])
    return sign + " ".join(parts)


_DURATIONS = ("m:ss", "h:mm:ss", "h:mm", "words")


def _relative(seconds: float) -> str:
    ahead = seconds >= 0
    span = abs(seconds)
    if span < 60:
        return "now"
    if span < 3600:
        said = f"{int(span // 60)} min"
    elif span < 86400:
        said = f"{int(span // 3600)} h"
    else:
        said = f"{int(span // 86400)} d"
    return f"in {said}" if ahead else f"{said} ago"


# -- text ----------------------------------------------------------------------


def _text(value: Any) -> str | None:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return str(_tidy(float(value))) if math.isfinite(value) else None
    return None


# -- lists ---------------------------------------------------------------------


def pick(data: Any, path: str) -> Any:
    """One value out of a widget's data by its path: "current.temp", an index
    "days[0].high", or a pluck through a list, "hourly[].temp", which gives the
    list of that field. The same paths the canvas's data elements take."""
    here: Any = data
    for part in [p for p in path.split(".") if p]:
        name, _, rest = part.partition("[")
        if name:
            if not isinstance(here, dict):
                return None
            here = here.get(name)
        if not rest:
            continue
        index = rest.rstrip("]")
        if not isinstance(here, list):
            return None
        if index == "":
            remaining = path.split(part + ".", 1)[1] if (part + ".") in path else ""
            return [pick(item, remaining) for item in here] if remaining else here
        try:
            here = here[int(index)]
        except (ValueError, IndexError):
            return None
    return here


def field_of(data: Any, path: str) -> Any:
    """`pick`, where an empty path or "$" is the item itself."""
    return data if path in ("", "$") else pick(data, path)


def _same(a: Any, b: Any) -> bool:
    if a == b and type(a) is type(b):
        return True
    ta, tb = _text(a), _text(b)
    return ta is not None and ta == tb


def _sort_key(value: Any) -> tuple[int, Any]:
    if isinstance(value, bool):
        return (0, float(value))
    if isinstance(value, (int, float)):
        return (0, float(value))
    if isinstance(value, str):
        if _ISO_START.match(value.strip()):
            at = instant(value)
            if at is not None:
                return (0, at)
        return (1, value.lower())
    return (2, str(value))


def _pick_first(item: Any, path: Any) -> Any:
    """A field, or the first of several that is not null."""
    for one in path if isinstance(path, list) else [path]:
        found = field_of(item, str(one))
        if found is not None:
            return found
    return None


def field_value(
    item: Any, spec: Any, *, zone: tzinfo | None = None, now: float | None = None
) -> Any:
    """One field of an item by its spec: a path; {"field": path or [paths],
    "convert": steps}; or {"minus": [a, b], "convert": steps}, a less b, in
    seconds for two times. Never raises."""
    try:
        return _field_value(item, spec, zone, time.time() if now is None else float(now))
    except Exception:
        return None


def _field_value(item: Any, spec: Any, zone: tzinfo | None, now: float) -> Any:
    if isinstance(spec, str):
        return field_of(item, spec)
    if not isinstance(spec, dict):
        return None
    if "minus" in spec:
        pair = spec.get("minus")
        if not (isinstance(pair, list) and len(pair) == 2):
            return None
        a, b = (_pick_first(item, p) for p in pair)
        ta, tb = (
            instant(a, zone) if isinstance(a, str) else None,
            instant(b, zone) if isinstance(b, str) else None,
        )
        if ta is not None and tb is not None:
            value: Any = _tidy(ta - tb)
        else:
            na, nb = _number(a), _number(b)
            value = None if na is None or nb is None else _tidy(na - nb)
    else:
        value = _pick_first(item, spec.get("field"))
    if "convert" in spec:
        value = convert(value, spec["convert"], zone=zone, now=now)
    return value


def _with_fields(item: Any, specs: dict[str, Any], zone: tzinfo | None, now: float) -> Any:
    if not isinstance(item, dict):
        return item
    made = dict(item)
    for name, spec in specs.items():
        made[str(name)] = _field_value(item, spec, zone, now)
    return made


def _keep(item: Any, test: dict[str, Any]) -> bool:
    value = field_of(item, str(test.get("field") or ""))
    if "equals" in test:
        return _same(value, test["equals"])
    if "not" in test:
        return not _same(value, test["not"])
    if "matches" in test:
        text = _text(value)
        try:
            return text is not None and re.search(str(test["matches"]), text) is not None
        except re.error:
            return False
    return True


# -- the steps -----------------------------------------------------------------

# Steps that take one value (a list of them is taken item by item).
_SCALAR = (
    "time",
    "minutes_until",
    "minutes_since",
    "relative",
    "duration",
    "minutes",
    "scale",
    "offset",
    "round",
    "clamp",
    "unit",
    "case",
    "truncate",
    "replace",
    "regex",
    "map",
)
_NUMERIC = ("minutes", "scale", "offset", "round", "clamp", "unit")
_LISTS = ("filter", "sort", "limit", "fields")
STEPS = _SCALAR + _LISTS
# Keys a step may carry beside its name.
_OPTIONS = {"time": ("tz",), "map": ("else",), "sort": ("desc",)}
_ALL_OPTIONS = frozenset(o for opts in _OPTIONS.values() for o in opts)


def _step_name(step: dict[str, Any]) -> str | None:
    names = [k for k in step if k not in _ALL_OPTIONS]
    return names[0] if len(names) == 1 else None


def _one(value: Any, name: str, step: dict[str, Any], zone: tzinfo | None, now: float) -> Any:
    """One scalar step on one value. Null for what it cannot do."""
    if value is None:
        return None
    arg = step.get(name)
    if name in ("time", "minutes_until", "minutes_since", "relative"):
        zone_here = zone
        if name == "time" and "tz" in step:
            zone_here = _zone_named(step.get("tz"))
            if zone_here is None:
                return None
        # A time written with no offset is one in the zone it is written in.
        at = instant(value, zone_here)
        if at is None:
            return None
        if name == "time":
            return format_time(at, str(arg), zone_here)
        if name == "minutes_until":
            return math.floor((at - now) / 60)
        if name == "minutes_since":
            return math.floor((now - at) / 60)
        return _relative(at - now)
    if name == "duration":
        seconds = _number(value)
        if seconds is None or arg not in _DURATIONS:
            return None
        return _duration(seconds, str(arg))
    if name in _NUMERIC:
        number = _number(value)
        if number is None:
            return None
        if name == "minutes":
            return int(number / 60)  # whole minutes, toward nought
        if name in ("scale", "offset"):
            by = _number(arg)
            if by is None:
                return None
            return _tidy(number * by if name == "scale" else number + by)
        if name == "round":
            digits = arg if isinstance(arg, int) and not isinstance(arg, bool) else None
            if digits is None:
                return None
            return round(number) if digits <= 0 else round(number, digits)
        if name == "clamp":
            if not (isinstance(arg, list) and len(arg) == 2):
                return None
            lo, hi = (_number(b) if b is not None else None for b in arg)
            if lo is not None:
                number = max(lo, number)
            if hi is not None:
                number = min(hi, number)
            return _tidy(number)
        turn = _UNITS.get(str(arg))
        if turn is None:
            return None
        return _tidy(turn(number) if callable(turn) else number * turn)
    # text
    text = _text(value)
    if name == "map":
        table = arg if isinstance(arg, dict) else {}
        if text is not None and text in table:
            return table[text]
        if "else" in step:
            fallback = step["else"]
            if isinstance(fallback, str):
                return fallback.replace("{}", text if text is not None else "")
            return fallback
        return value
    if text is None:
        return None
    if name == "case":
        return {"upper": text.upper(), "lower": text.lower(), "title": text.title()}.get(str(arg))
    if name == "truncate":
        if not isinstance(arg, int) or isinstance(arg, bool) or arg < 1:
            return None
        return text if len(text) <= arg else text[: arg - 1].rstrip() + "…"
    if name in ("replace", "regex"):
        if not (isinstance(arg, list) and len(arg) == 2):
            return None
        old, new = str(arg[0]), str(arg[1])
        if name == "replace":
            return text.replace(old, new)
        try:
            return re.sub(old, new, text)
        except (re.error, IndexError):
            return None
    return None


def _apply(value: Any, step: Any, zone: tzinfo | None, now: float) -> Any:
    if isinstance(step, str):
        step = {"time": step}
    if not isinstance(step, dict):
        return value
    name = _step_name(step)
    if name is None or name not in STEPS:
        return value  # an unknown step is passed over (and warned of)
    if value is None:
        return None
    arg = step.get(name)
    if name in _LISTS:
        if name == "fields":
            if not isinstance(arg, dict):
                return value
            if isinstance(value, list):
                return [_with_fields(item, arg, zone, now) for item in value]
            return _with_fields(value, arg, zone, now) if isinstance(value, dict) else None
        if not isinstance(value, list):
            return None
        if name == "filter":
            if not isinstance(arg, dict):
                return value
            return [item for item in value if _keep(item, arg)]
        if name == "limit":
            if not isinstance(arg, int) or isinstance(arg, bool) or arg < 0:
                return value
            return value[:arg]
        path = str(arg) if isinstance(arg, str) else ""
        keyed = [(field_of(item, path), item) for item in value]
        present = [(k, i) for k, i in keyed if k is not None]
        missing = [i for k, i in keyed if k is None]
        present.sort(key=lambda p: _sort_key(p[0]), reverse=step.get("desc") is True)
        return [i for _, i in present] + missing
    # One value, or each of a list, or a detailed history's numbers.
    if isinstance(value, list):
        return [_one(item, name, step, zone, now) for item in value]
    if isinstance(value, dict):
        if name in _NUMERIC and isinstance(value.get("points"), list):
            made = dict(value)
            for part in ("points", "min", "max"):
                if isinstance(value.get(part), list):
                    made[part] = [_one(n, name, step, zone, now) for n in value[part]]
            return made
        return None
    return _one(value, name, step, zone, now)


def convert(value: Any, steps: Any, *, zone: tzinfo | None = None, now: float | None = None) -> Any:
    """`value` after `steps` (one step or a list), in `zone` (None: the
    system's) at `now` (seconds since the epoch; the clock's by default).
    Never raises; never changes the value it is given."""
    moment = time.time() if now is None else float(now)
    for step in steps if isinstance(steps, list) else [steps]:
        try:
            value = _apply(value, step, zone, moment)
        except Exception:
            value = None
    return value


# -- what is wrong with the steps, for the warnings ----------------------------


def _near(word: str, choices: Any) -> str:
    match = difflib.get_close_matches(word, list(choices), n=1, cutoff=0.75)
    return f' (did you mean "{match[0]}"?)' if match else ""


def _int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _regex_problem(pattern: Any) -> str | None:
    try:
        re.compile(str(pattern))
    except re.error as err:
        return f'bad regular expression "{pattern}": {err}'
    return None


def _step_problems(step: Any) -> list[tuple[str, str]]:
    """(where under the step, what is wrong) for one step."""
    if isinstance(step, str):
        step = {"time": step}
    if not isinstance(step, dict):
        return [("", 'a step is an object such as {"time": "H:mm"}, or a time pattern')]
    names = [k for k in step if k not in _ALL_OPTIONS]
    if not names:
        return [("", "a step with no conversion in it")]
    if len(names) > 1:
        unknown = [n for n in names if n not in STEPS]
        if unknown:
            n = unknown[0]
            return [("", f'unknown conversion "{n}"{_near(n, STEPS)}')]
        return [("", f"one conversion a step: this one has {', '.join(names)}")]
    name = names[0]
    if name not in STEPS:
        return [("", f'unknown conversion "{name}"{_near(name, STEPS)}')]
    arg = step[name]
    out: list[tuple[str, str]] = []
    for option in step:
        if option != name and option not in _OPTIONS.get(name, ()):
            out.append(("", f'"{option}" does nothing on a {name} step'))

    def bad(problem: str) -> None:
        out.append(("", problem))

    if name == "time":
        problem = _pattern_problem(arg)
        if problem:
            bad(problem)
        if "tz" in step and _zone_named(step["tz"]) is None:
            bad(f'unknown time zone "{step["tz"]}" (a name such as "Australia/Melbourne")')
    elif name in ("minutes_until", "minutes_since", "relative", "minutes"):
        if arg is not True:
            bad(f'write {{"{name}": true}}')
    elif name == "duration":
        if arg not in _DURATIONS:
            bad(f'unknown duration form "{arg}": one of {", ".join(_DURATIONS)}')
    elif name in ("scale", "offset"):
        if not _num(arg):
            bad(f"{name} takes a number")
    elif name == "round":
        if not _int(arg):
            bad("round takes a whole number of digits")
    elif name == "clamp":
        if not (isinstance(arg, list) and len(arg) == 2 and all(b is None or _num(b) for b in arg)):
            bad("clamp takes [low, high], either may be null")
    elif name == "unit":
        if str(arg) not in _UNITS:
            bad(f'unknown unit pair "{arg}"{_near(str(arg), _UNITS)}')
    elif name == "case":
        if arg not in ("upper", "lower", "title"):
            bad('case is "upper", "lower" or "title"')
    elif name in ("truncate", "limit"):
        if not _int(arg) or arg < (1 if name == "truncate" else 0):
            bad(f"{name} takes a whole number")
    elif name in ("replace", "regex"):
        if not (isinstance(arg, list) and len(arg) == 2 and all(isinstance(a, str) for a in arg)):
            bad(f"{name} takes [from, to], two pieces of text")
        elif name == "regex":
            problem = _regex_problem(arg[0])
            if problem:
                bad(problem)
    elif name == "map":
        if not isinstance(arg, dict):
            bad('map takes an object, such as {"on": "Open", "off": "Shut"}')
    elif name == "filter":
        tests = [t for t in ("equals", "matches", "not") if isinstance(arg, dict) and t in arg]
        if not isinstance(arg, dict):
            bad('filter takes an object, such as {"field": "kind", "equals": "train"}')
        elif not tests:
            bad('filter has no test: give it "equals", "matches" or "not"')
        elif "matches" in arg:
            problem = _regex_problem(arg["matches"])
            if problem:
                bad(problem)
        if isinstance(arg, dict) and "field" in arg and not isinstance(arg["field"], str):
            bad("filter's field is a path, as text")
    elif name == "sort":
        if not isinstance(arg, str):
            bad("sort takes a path, as text")
    elif name == "fields":
        if not isinstance(arg, dict) or not arg:
            bad('fields takes an object of names, such as {"late": {"minus": ["a", "b"]}}')
        else:
            for field, spec in arg.items():
                out.extend((f".fields.{field}{w}", p) for w, p in field_problems(spec))
    return out


def field_problems(spec: Any) -> list[tuple[str, str]]:
    """What is wrong with one "fields" entry, or with one of "rows" in its
    object form ({"field": path, "convert": steps})."""
    if isinstance(spec, str):
        return []
    if not isinstance(spec, dict):
        return [("", 'a field is a path, or {"field": path, "convert": [...]}')]
    out: list[tuple[str, str]] = []
    if "minus" in spec:
        pair = spec["minus"]
        if not (
            isinstance(pair, list)
            and len(pair) == 2
            and all(isinstance(p, (str, list)) for p in pair)
        ):
            out.append(("", "minus takes [path, path]: the first less the second"))
    elif "field" in spec:
        path = spec["field"]
        if not (
            isinstance(path, str)
            or (isinstance(path, list) and path and all(isinstance(p, str) for p in path))
        ):
            out.append(("", "field is a path, or a list of paths (the first that is not null)"))
    else:
        out.append(("", 'a field needs "field" or "minus"'))
    for key in spec:
        if key not in ("field", "minus", "convert"):
            out.append(
                ("", f'"{key}" does nothing on a field{_near(key, ("field", "minus", "convert"))}')
            )
    if "convert" in spec:
        out.extend((f" > convert{w}", p) for w, p in problems(spec["convert"]))
    return out


def problems(steps: Any) -> list[tuple[str, str]]:
    """What is wrong with a "convert": (where, as "[2]" or "[2].fields.late
    > convert[0]", what is wrong). Empty when nothing is."""
    if not isinstance(steps, (list, dict, str)):
        return [("", "convert is a step, or a list of steps")]
    out: list[tuple[str, str]] = []
    for i, step in enumerate(steps if isinstance(steps, list) else [steps]):
        out.extend((f"[{i}]{w}", p) for w, p in _step_problems(step))
    return out
