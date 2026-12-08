"""Show-when rules on grid dashboard tiles.

A grid ``Cell`` may carry ``show_when``: a list of rules joined by "all" or
"any". While the rules hold, the tile shows its own widget; when they don't,
it shows ``otherwise`` (another widget in the same box) or, with no
``otherwise``, nothing at all (the box is drawn in the page background).

Four rule kinds, each read as part of a sentence:

* ``entity``  "when Front door is open": a Home Assistant entity's state, or
  one of its attributes, compared with ``is`` / ``is_not`` (text) or
  ``above`` / ``below`` (numbers).
* ``time``    "between 07:00 and 09:00": local wall clock, start inclusive,
  end exclusive, crossing midnight when start is later than end.
* ``days``    "on weekdays": the local weekday, 0 = Monday .. 6 = Sunday.
* ``device``  "only on Kitchen panel": the display the frame is drawn for.

The models here are the strict shape the API validates against. A stored
page is read leniently (``lenient_show_when``): a rule this version can't
read is dropped with a warning instead of failing the whole page store, so a
hand-edited or newer pages.json never stops the server starting.

mypy --strict applies via app.state.
"""

from __future__ import annotations

import logging
import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

logger = logging.getLogger(__name__)

# Home Assistant entity ids: ``<domain>.<object_id>``, lower-case letters,
# digits and underscores.
ENTITY_ID_RE: re.Pattern[str] = re.compile(r"^[a-z_][a-z0-9_]*\.[a-z0-9_]+$")
HHMM_RE: re.Pattern[str] = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
# Attribute names are free-form in HA but in practice snake_case words.
ATTRIBUTE_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_ .-]{0,63}$")

MAX_RULES = 12
RULE_KINDS: tuple[str, ...] = ("entity", "time", "days", "device")
ENTITY_OPS: tuple[str, ...] = ("is", "is_not", "above", "below")


class EntityRule(BaseModel):
    """ "when <entity> [attribute] is / is not / above / below <value>"."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["entity"] = "entity"
    entity_id: str
    attribute: str | None = None
    op: Literal["is", "is_not", "above", "below"] = "is"
    value: str | float = ""

    @field_validator("entity_id")
    @classmethod
    def _entity_id(cls, v: str) -> str:
        v = (v or "").strip()
        if not ENTITY_ID_RE.match(v):
            raise ValueError("entity id must look like domain.name, for example binary_sensor.door")
        return v

    @field_validator("attribute")
    @classmethod
    def _attribute(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if not v:
            return None
        if not ATTRIBUTE_RE.match(v):
            raise ValueError("attribute name has characters Home Assistant doesn't use")
        return v

    @model_validator(mode="after")
    def _value_fits_op(self) -> EntityRule:
        if self.op in ("above", "below"):
            try:
                number = float(self.value)
            except (TypeError, ValueError):
                raise ValueError(f"'{self.op}' needs a number") from None
            object.__setattr__(self, "value", number)
        else:
            text = self.value
            if isinstance(text, float) and text.is_integer():
                text = str(int(text))
            object.__setattr__(self, "value", str(text).strip()[:200])
        return self


class TimeRule(BaseModel):
    """ "between <start> and <end>", local time, end exclusive."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["time"] = "time"
    start: str
    end: str

    @field_validator("start", "end")
    @classmethod
    def _hhmm(cls, v: str) -> str:
        v = (v or "").strip()
        if not HHMM_RE.match(v):
            raise ValueError("time must be HH:MM, 24-hour")
        return v

    @model_validator(mode="after")
    def _not_empty(self) -> TimeRule:
        if self.start == self.end:
            raise ValueError("start and end are the same time")
        return self


class DaysRule(BaseModel):
    """ "on <days>", 0 = Monday .. 6 = Sunday."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["days"] = "days"
    days: list[int]

    @field_validator("days")
    @classmethod
    def _days(cls, v: list[int]) -> list[int]:
        if not v:
            raise ValueError("pick at least one day")
        if any(isinstance(d, bool) or not isinstance(d, int) or not 0 <= d <= 6 for d in v):
            raise ValueError("days are numbers 0 (Monday) to 6 (Sunday)")
        return sorted(set(v))


class DeviceRule(BaseModel):
    """ "only on <display>[, <display> ...]"."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["device"] = "device"
    device_ids: list[str]

    @field_validator("device_ids")
    @classmethod
    def _ids(cls, v: list[str]) -> list[str]:
        cleaned = list(dict.fromkeys(str(d).strip() for d in v if str(d).strip()))
        if not cleaned:
            raise ValueError("pick at least one display")
        return cleaned


TileRule = Annotated[EntityRule | TimeRule | DaysRule | DeviceRule, Field(discriminator="kind")]


class ShowWhen(BaseModel):
    """The rules on one tile. An empty list never gets stored: no rules is
    "always shown", which is what an absent field already means."""

    model_config = ConfigDict(extra="forbid")

    match: Literal["all", "any"] = "all"
    rules: list[TileRule] = Field(default_factory=list, max_length=MAX_RULES)

    def entity_ids(self) -> set[str]:
        return {r.entity_id for r in self.rules if isinstance(r, EntityRule)}

    def has_kind(self, kind: str) -> bool:
        return any(r.kind == kind for r in self.rules)


class TileContent(BaseModel):
    """What a tile shows when its rules don't hold: the same content fields
    a cell has, without its box. ``plugin`` None (or empty) means nothing."""

    model_config = ConfigDict(extra="forbid")

    plugin: str | None = None
    options: dict[str, Any] = Field(default_factory=dict)
    theme: str | None = None
    style: str | None = None
    font: str | None = None
    zoom: float = Field(default=1.0, ge=0.25, le=3.0)

    @field_validator("plugin")
    @classmethod
    def _plugin(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        return v or None


def lenient_show_when(value: Any) -> Any:
    """Read a stored ``show_when`` without letting one bad rule fail the page.

    Rules that don't validate are dropped and logged. A value that isn't an
    object at all, or has no readable rules left, reads as None (always
    shown). Already-parsed models pass straight through."""
    if value is None or isinstance(value, ShowWhen):
        return value
    if not isinstance(value, dict):
        logger.warning("tile rules: ignored a show_when that is not an object")
        return None
    match = value.get("match", "all")
    if match not in ("all", "any"):
        match = "all"
    kept: list[Any] = []
    for raw in value.get("rules") or []:
        try:
            kept.append(ShowWhen.model_validate({"rules": [raw]}).rules[0])
        except ValidationError as err:
            logger.warning("tile rules: dropped a rule that can't be read: %s", err.errors()[0])
    if not kept:
        return None
    return ShowWhen(match=match, rules=kept[:MAX_RULES])


def lenient_otherwise(value: Any) -> Any:
    """Read a stored ``otherwise``; anything unreadable reads as None."""
    if value is None or isinstance(value, TileContent):
        return value
    try:
        return TileContent.model_validate(value)
    except ValidationError as err:
        logger.warning("tile rules: ignored an otherwise that can't be read: %s", err.errors()[0])
        return None
