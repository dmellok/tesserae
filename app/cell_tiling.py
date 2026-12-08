"""Tiling rules for a grid dashboard's cells, without Flask.

The grid editor keeps a dashboard's cells as a tiling of the panel: every
cell inside it, none overlapping, no holes. These functions check that and
make the changes the editor offers on the preview, each returning a new
list of cells (the input is never changed):

* ``validate`` says in plain words what is wrong with a cell set, or None;
* ``split`` cuts a cell in half and puts a new empty cell on one side;
* ``fill_hole`` gives a freed rectangle to the neighbours that cover one of
  its edges exactly, or leaves an empty cell there when none do;
* ``remove`` empties a cell that holds a widget, and merges an empty one;
* ``move_beside`` moves one cell's widget next to another cell;
* ``swap`` exchanges two cells' widgets;
* ``duplicate`` and ``paste`` copy a widget into a cell.

A cell's "content" is everything but its box and id (``CONTENT_FIELDS``):
moving a widget moves its content, the boxes stay where they are.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from typing import Any, Final

from app.state.page_store import Cell

# Everything that makes a cell "this widget" as opposed to "this box".
CONTENT_FIELDS: Final = (
    "plugin",
    "options",
    "theme",
    "style",
    "font",
    "zoom",
    "padding_override",
    "dither",
    "on_tap",
    "on_swipe",
    "on_slide",
    "update_on_change",
    "update_schedule",
    # "Show when" rules and their alternative travel with the widget.
    "show_when",
    "otherwise",
)

# The smallest side a cell may have, in panel pixels, when it is new or its
# box changed. Cells already saved smaller keep their size.
MIN_CELL_PX: Final = 8

SIDES: Final = ("left", "right", "top", "bottom")

Rect = tuple[int, int, int, int]


class TilingError(ValueError):
    """A change that can't be made. The message is shown to the user."""


def rect(c: Cell) -> Rect:
    return (c.x, c.y, c.w, c.h)


def new_id(taken: Iterable[str]) -> str:
    used = set(taken)
    while True:
        cid = uuid.uuid4().hex[:8]
        if cid not in used:
            return cid


def empty_content() -> dict[str, Any]:
    """The content fields of a cell with no widget."""
    blank = Cell(id="_", x=0, y=0, w=1, h=1)
    return {f: getattr(blank, f) for f in CONTENT_FIELDS}


def content_of(c: Cell) -> dict[str, Any]:
    return {f: getattr(c, f) for f in CONTENT_FIELDS}


def min_side(panel_w: int, panel_h: int) -> tuple[int, int]:
    """The smallest width and height a split may leave: 6% of the axis, at
    least 8 px (the editor's own rule for dragging)."""
    return (max(MIN_CELL_PX, round(panel_w * 0.06)), max(MIN_CELL_PX, round(panel_h * 0.06)))


# ---------------------------------------------------------------- checking


def _area_uncovered(rects: Sequence[Rect], width: int, height: int) -> int:
    """Pixels of the ``width`` x ``height`` panel no rectangle covers."""
    xs = sorted(
        {0, width, *(min(width, max(0, x)) for x, _, _, _ in rects)}
        | {min(width, max(0, x + w)) for x, _, w, _ in rects}
    )
    ys = sorted(
        {0, height, *(min(height, max(0, y)) for _, y, _, _ in rects)}
        | {min(height, max(0, y + h)) for _, y, _, h in rects}
    )
    hole = 0
    for i in range(len(xs) - 1):
        x0, x1 = xs[i], xs[i + 1]
        if x1 <= x0:
            continue
        for j in range(len(ys) - 1):
            y0, y1 = ys[j], ys[j + 1]
            if y1 <= y0:
                continue
            if not any(x <= x0 and x1 <= x + w and y <= y0 and y1 <= y + h for x, y, w, h in rects):
                hole += (x1 - x0) * (y1 - y0)
    return hole


def uncovered_area(
    cells: Sequence[Cell], width: int, height: int, *, skip: Iterable[str] = ()
) -> int:
    skipped = set(skip)
    return _area_uncovered([rect(c) for c in cells if c.id not in skipped], width, height)


def _overlap(a: Rect, b: Rect) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


def validate(
    cells: Sequence[Cell],
    width: int,
    height: int,
    *,
    skip: Iterable[str] = (),
    allowed_hole: int = 0,
    unchanged: Iterable[str] = (),
) -> str | None:
    """What is wrong with ``cells`` as a tiling of the panel, or None.

    ``skip`` names cells that may lie over the others (a status bar drawn
    over the dashboard). ``allowed_hole`` is how many pixels may stay
    uncovered: 0 for a whole tiling, more for an older layout that already
    had gaps (a change may not make them bigger). ``unchanged`` names cells
    whose box is the saved one: they keep a size below the minimum."""
    if not cells:
        return "A dashboard needs at least one cell."
    ids = [c.id for c in cells]
    if len(set(ids)) != len(ids):
        return "Two cells have the same id."
    skipped = set(skip)
    keep = set(unchanged)
    for c in cells:
        if c.x < 0 or c.y < 0 or c.x + c.w > width or c.y + c.h > height:
            return "A cell reaches outside the display."
        if c.id not in keep and (c.w < MIN_CELL_PX or c.h < MIN_CELL_PX):
            return f"A cell is smaller than {MIN_CELL_PX} px."
    tiles = [c for c in cells if c.id not in skipped]
    for i, a in enumerate(tiles):
        for b in tiles[i + 1 :]:
            if _overlap(rect(a), rect(b)):
                return "Two cells overlap."
    if _area_uncovered([rect(c) for c in tiles], width, height) > allowed_hole:
        return "The cells leave a gap on the display."
    return None


# ---------------------------------------------------------------- changes


def _find(cells: Sequence[Cell], cid: str) -> Cell:
    for c in cells:
        if c.id == cid:
            return c
    raise TilingError("That cell is gone. Reload the editor.")


def split_rect(r: Rect, side: str, min_w: int, min_h: int) -> tuple[Rect, Rect] | None:
    """Cut ``r`` in half. Returns (the part that stays, the new part on
    ``side``), or None when a half would be under the minimum."""
    x, y, w, h = r
    if side in ("left", "right"):
        half = w // 2
        if half < min_w or w - half < min_w:
            return None
        if side == "right":
            return (x, y, half, h), (x + half, y, w - half, h)
        return (x + half, y, w - half, h), (x, y, half, h)
    if side in ("top", "bottom"):
        half = h // 2
        if half < min_h or h - half < min_h:
            return None
        if side == "bottom":
            return (x, y, w, half), (x, y + half, w, h - half)
        return (x, y + half, w, h - half), (x, y, w, half)
    raise TilingError(f"Unknown side {side!r}.")


def _with_rect(c: Cell, r: Rect) -> Cell:
    return c.model_copy(update={"x": r[0], "y": r[1], "w": r[2], "h": r[3]})


def split(
    cells: Sequence[Cell],
    cid: str,
    side: str,
    *,
    min_w: int,
    min_h: int,
    content: dict[str, Any] | None = None,
    cell_id: str | None = None,
) -> tuple[list[Cell], str]:
    """Split cell ``cid``; the new half on ``side`` gets ``content`` (empty
    when None). Returns the new cells and the new cell's id. The new cell
    sits right after the one it came from in the list."""
    target = _find(cells, cid)
    parts = split_rect(rect(target), side, min_w, min_h)
    if parts is None:
        raise TilingError("That cell is too small to split.")
    stay, fresh = parts
    nid = cell_id or new_id(c.id for c in cells)
    added = Cell(id=nid, x=fresh[0], y=fresh[1], w=fresh[2], h=fresh[3])
    if content:
        added = added.model_copy(update=content)
    out: list[Cell] = []
    for c in cells:
        if c.id == cid:
            out.append(_with_rect(c, stay))
            out.append(added)
        else:
            out.append(c)
    return out, nid


def _absorbers(cells: Sequence[Cell], hole: Rect, skip: set[str]) -> list[list[Cell]]:
    """Every way neighbours can take ``hole`` over: for each side, the cells
    beside it whose edges cover that side of the hole exactly and stay
    within its span. Best first: an empty cell, then fewer cells, then the
    longer shared edge."""
    x0, y0, w, h = hole
    x1, y1 = x0 + w, y0 + h
    others = [c for c in cells if c.id not in skip]

    def tiles(cs: list[Cell], key: str, length: str, lo: int, hi: int) -> bool:
        cursor = lo
        for c in cs:
            if getattr(c, key) != cursor:
                return False
            cursor = getattr(c, key) + getattr(c, length)
        return bool(cs) and cursor == hi

    found: list[list[Cell]] = []
    left = sorted(
        (c for c in others if c.x + c.w == x0 and c.y >= y0 and c.y + c.h <= y1), key=lambda c: c.y
    )
    right = sorted(
        (c for c in others if c.x == x1 and c.y >= y0 and c.y + c.h <= y1), key=lambda c: c.y
    )
    above = sorted(
        (c for c in others if c.y + c.h == y0 and c.x >= x0 and c.x + c.w <= x1), key=lambda c: c.x
    )
    below = sorted(
        (c for c in others if c.y == y1 and c.x >= x0 and c.x + c.w <= x1), key=lambda c: c.x
    )
    for cs, key, length, lo, hi in (
        (left, "y", "h", y0, y1),
        (right, "y", "h", y0, y1),
        (above, "x", "w", x0, x1),
        (below, "x", "w", x0, x1),
    ):
        if tiles(cs, key, length, lo, hi):
            found.append(cs)

    def rank(cs: list[Cell]) -> tuple[int, int, int]:
        empty = 0 if all(not c.plugin for c in cs) else 1
        edge = h if cs[0] in left or cs[0] in right else w
        return (empty, len(cs), -edge)

    return sorted(found, key=rank)


def _grow_into(c: Cell, hole: Rect) -> Cell:
    x0, y0, w, h = hole
    if c.x + c.w == x0:  # left of the hole
        return _with_rect(c, (c.x, c.y, c.w + w, c.h))
    if c.x == x0 + w:  # right of it
        return _with_rect(c, (x0, c.y, c.w + w, c.h))
    if c.y + c.h == y0:  # above
        return _with_rect(c, (c.x, c.y, c.w, c.h + h))
    return _with_rect(c, (c.x, y0, c.w, c.h + h))  # below


def can_merge(cells: Sequence[Cell], hole: Rect, *, skip: Iterable[str] = ()) -> bool:
    return bool(_absorbers(cells, hole, set(skip)))


def fill_hole(
    cells: Sequence[Cell], hole: Rect, *, skip: Iterable[str] = (), cell_id: str | None = None
) -> tuple[list[Cell], str | None]:
    """Fill a rectangle no cell covers any more.

    Neighbours that cover one of its edges exactly (one cell, or a row or
    column of them inside its span) grow into it; an empty neighbour is
    picked first, then the fewest cells, then the longest edge. When no side
    works an empty cell takes the space. Returns the cells and the id of the
    new empty cell, or None when neighbours took it."""
    options = _absorbers(cells, hole, set(skip))
    if options:
        grow = {c.id for c in options[0]}
        return [_grow_into(c, hole) if c.id in grow else c for c in cells], None
    nid = cell_id or new_id(c.id for c in cells)
    x, y, w, h = hole
    return [*cells, Cell(id=nid, x=x, y=y, w=w, h=h)], nid


NO_MERGE_REASON: Final = (
    "This empty space stays: no neighbour lines up with a whole side of it. "
    "Drag an edge next to it to make one line up, or put a widget in it."
)


def remove(cells: Sequence[Cell], cid: str, *, skip: Iterable[str] = ()) -> tuple[list[Cell], str]:
    """Remove what's in a cell. A widget leaves an empty cell behind; an
    empty cell is merged into its neighbours when they line up with one of
    its sides. Returns the cells and a short message for the user; raises
    ``TilingError`` with the reason when an empty cell has to stay."""
    target = _find(cells, cid)
    skipped = set(skip)
    if cid in skipped:
        raise TilingError("The status bar is turned off in Layout.")
    if target.plugin:
        emptied = target.model_copy(update=empty_content())
        return [emptied if c.id == cid else c for c in cells], "Widget removed. The space is empty."
    rest = [c for c in cells if c.id != cid]
    if not _absorbers(rest, rect(target), skipped):
        raise TilingError(NO_MERGE_REASON)
    out, _ = fill_hole(rest, rect(target), skip=skipped)
    return out, "Empty space removed."


def swap(cells: Sequence[Cell], a: str, b: str) -> list[Cell]:
    ca, cb = _find(cells, a), _find(cells, b)
    if a == b:
        return list(cells)
    sa, sb = content_of(ca), content_of(cb)
    return [
        c.model_copy(update=sb) if c.id == a else c.model_copy(update=sa) if c.id == b else c
        for c in cells
    ]


def move_beside(
    cells: Sequence[Cell],
    src: str,
    target: str,
    side: str,
    *,
    min_w: int,
    min_h: int,
    skip: Iterable[str] = (),
) -> tuple[list[Cell], str]:
    """Move ``src``'s widget beside ``target``: the target is cut in half on
    ``side`` and the widget goes in the new half. The space it left is
    filled by ``fill_hole``. Returns the cells and the id of the cell the
    widget is now in."""
    if src == target:
        raise TilingError("Drop it on another cell.")
    moving = _find(cells, src)
    _find(cells, target)
    skipped = set(skip)
    if src in skipped or target in skipped:
        raise TilingError("The status bar can't be moved.")
    rest = [c for c in cells if c.id != src]
    out, nid = split(
        rest, target, side, min_w=min_w, min_h=min_h, content=content_of(moving), cell_id=src
    )
    out, _ = fill_hole(out, rect(moving), skip=skipped)
    return out, nid


def duplicate(
    cells: Sequence[Cell], cid: str, *, min_w: int, min_h: int, skip: Iterable[str] = ()
) -> tuple[list[Cell], str]:
    """Split a cell along its long side and copy its widget into the new
    half (to the right of a wide cell, below a tall one)."""
    source = _find(cells, cid)
    if cid in set(skip):
        raise TilingError("The status bar can't be copied.")
    if not source.plugin:
        raise TilingError("Nothing to copy: the cell is empty.")
    side = "right" if source.w >= source.h else "bottom"
    try:
        return split(cells, cid, side, min_w=min_w, min_h=min_h, content=content_of(source))
    except TilingError:
        other = "bottom" if side == "right" else "right"
        return split(cells, cid, other, min_w=min_w, min_h=min_h, content=content_of(source))


def paste(cells: Sequence[Cell], cid: str, content: dict[str, Any]) -> list[Cell]:
    """Put copied content into a cell, replacing what it held."""
    _find(cells, cid)
    clean = {k: v for k, v in content.items() if k in CONTENT_FIELDS}
    base = empty_content()
    return [c.model_copy(update={**base, **clean}) if c.id == cid else c for c in cells]
