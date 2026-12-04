"""Starter dashboards: a few ready-made dashboards shipped with the server (#541).

Each file in ``app/starters/`` is an ordinary export (see :mod:`app.bundle`)
with one extra top-level key, ``starter``, that the import ignores::

    "starter": {
      "title": "Week",
      "description": "One line for the list.",
      "order": 3,
      "author": {"name": "...", "github": "..."},
      "designed_for": "600 × 448",
      "setup": ["What to fill in after importing."],
      "catalog_widgets": {"<widget id>": "<its name in the catalog>"}
    }

A starter is offered, never applied on its own: choosing one hands the file's
bytes to the same preview and confirmation an uploaded file gets, so ids, the
Replace or copy choice and the missing-widget notes all behave as they do for
that file imported by hand.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app import bundle

logger = logging.getLogger(__name__)

STARTERS_DIR = Path(__file__).resolve().parent / "starters"
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


@dataclass(frozen=True)
class Starter:
    slug: str
    title: str
    description: str
    order: int
    author: str
    author_url: str
    designed_for: str
    setup: tuple[str, ...]
    # Every widget the dashboards in the file use.
    requires: tuple[str, ...]
    # widget id -> the name it is listed under in the catalog, for the ones
    # that are not bundled with the server.
    catalog_widgets: dict[str, str] = field(default_factory=dict)
    raw: bytes = b""


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _load(path: Path) -> Starter | None:
    slug = path.stem
    if not _SLUG_RE.match(slug):
        return None
    try:
        raw = path.read_bytes()
        doc = bundle.read_bundle(raw)
    except (OSError, bundle.BundleError) as err:
        logger.warning("starter %s is unreadable and is not offered: %s", path.name, err)
        return None
    meta = doc.get("starter")
    if not isinstance(meta, dict) or not doc.get("dashboards"):
        return None
    raw_author = meta.get("author")
    author: dict[str, Any] = raw_author if isinstance(raw_author, dict) else {}
    github = _text(author.get("github"))
    requires: set[str] = set()
    for entry in doc["dashboards"]:
        requires |= bundle._page_plugins(entry["page"])
    order = meta.get("order")
    catalog = meta.get("catalog_widgets")
    setup = meta.get("setup")
    return Starter(
        slug=slug,
        title=_text(meta.get("title")) or slug,
        description=_text(meta.get("description")),
        order=order if type(order) is int else 1000,
        author=_text(author.get("name")) or github,
        author_url=f"https://github.com/{github}" if re.fullmatch(r"[A-Za-z0-9-]+", github) else "",
        designed_for=_text(meta.get("designed_for")),
        setup=tuple(s for s in map(_text, setup if isinstance(setup, list) else []) if s),
        requires=tuple(sorted(requires)),
        catalog_widgets={
            str(k): _text(v) or str(k)
            for k, v in (catalog if isinstance(catalog, dict) else {}).items()
        },
        raw=raw,
    )


def list_starters(directory: Path | None = None) -> list[Starter]:
    """Every starter that reads as an export, in the order they are offered."""
    found = [_load(p) for p in sorted((directory or STARTERS_DIR).glob("*.json"))]
    return sorted((s for s in found if s is not None), key=lambda s: (s.order, s.title))


def get_starter(slug: str, directory: Path | None = None) -> Starter | None:
    if not _SLUG_RE.match(slug or ""):
        return None
    path = (directory or STARTERS_DIR) / f"{slug}.json"
    return _load(path) if path.is_file() else None


def missing_widgets(starter: Starter, registry: Any) -> list[dict[str, str]]:
    """The widgets this server lacks for ``starter``, with the name to look
    for in the catalog."""
    return [
        {
            "id": plugin_id,
            "name": starter.catalog_widgets.get(plugin_id, plugin_id),
            # The catalog's search matches words of a name, not a raw id.
            "query": starter.catalog_widgets.get(plugin_id) or plugin_id.replace("_", " "),
        }
        for plugin_id in starter.requires
        if registry.get(plugin_id) is None
    ]
