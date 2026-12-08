"""The grid editor's tiling rules (app/cell_tiling.py): checking a cell set,
split, hole filling, remove, move beside, swap, duplicate and paste."""

from __future__ import annotations

import pytest

from app import cell_tiling as T
from app.state.page_store import Cell

W, H = 800, 480


def c(cid: str, x: int, y: int, w: int, h: int, plugin: str | None = "clock") -> Cell:
    return Cell(id=cid, plugin=plugin, x=x, y=y, w=w, h=h, options={"k": cid} if plugin else {})


def boxes(cells: list[Cell]) -> dict[str, tuple[int, int, int, int]]:
    return {x.id: T.rect(x) for x in cells}


def ok(cells: list[Cell]) -> None:
    assert T.validate(cells, W, H) is None


# ---------------------------------------------------------------- validate


def test_validate_accepts_a_whole_tiling() -> None:
    ok([c("a", 0, 0, 400, 480), c("b", 400, 0, 400, 240), c("d", 400, 240, 400, 240)])


@pytest.mark.parametrize(
    ("cells", "message"),
    [
        ([], "at least one cell"),
        ([c("a", 0, 0, 400, 480), c("a", 400, 0, 400, 480)], "same id"),
        ([c("a", 0, 0, 801, 480)], "outside the display"),
        ([c("a", 0, 0, 500, 480), c("b", 400, 0, 400, 480)], "overlap"),
        ([c("a", 0, 0, 400, 480)], "gap"),
        ([c("a", 0, 0, 796, 480), c("b", 796, 0, 4, 480)], "smaller than"),
    ],
)
def test_validate_says_what_is_wrong(cells: list[Cell], message: str) -> None:
    out = T.validate(cells, W, H)
    assert out is not None and message in out


def test_validate_lets_an_older_gap_stay_but_not_grow() -> None:
    holey = [c("a", 0, 0, 400, 480)]
    assert T.validate(holey, W, H, allowed_hole=400 * 480) is None
    assert T.validate(holey, W, H, allowed_hole=400 * 480 - 1) is not None


def test_validate_keeps_a_saved_small_cell_and_skips_an_overlay_bar() -> None:
    cells = [c("a", 0, 0, 796, 480), c("b", 796, 0, 4, 480)]
    assert T.validate(cells, W, H, unchanged={"b"}) is None
    bar = c("bar", 0, 0, 800, 48)
    assert T.validate([bar, c("a", 0, 0, 800, 480)], W, H, skip={"bar"}) is None


# ---------------------------------------------------------------- split


@pytest.mark.parametrize(
    ("side", "stay", "new"),
    [
        ("right", (0, 0, 400, 480), (400, 0, 400, 480)),
        ("left", (400, 0, 400, 480), (0, 0, 400, 480)),
        ("bottom", (0, 0, 800, 240), (0, 240, 800, 240)),
        ("top", (0, 240, 800, 240), (0, 0, 800, 240)),
    ],
)
def test_split_puts_an_empty_half_on_the_side(side: str, stay: tuple, new: tuple) -> None:
    cells, nid = T.split([c("a", 0, 0, 800, 480)], "a", side, min_w=48, min_h=29)
    assert boxes(cells) == {"a": stay, nid: new}
    assert [x.id for x in cells] == ["a", nid]
    added = cells[1]
    assert added.plugin is None and added.options == {}
    ok(cells)


def test_split_refuses_a_cell_too_small() -> None:
    with pytest.raises(T.TilingError, match="too small"):
        T.split([c("a", 0, 0, 90, 480), c("b", 90, 0, 710, 480)], "a", "right", min_w=48, min_h=29)


# ---------------------------------------------------------------- fill_hole


def test_hole_goes_to_the_one_neighbour_that_covers_an_edge() -> None:
    cells = [c("a", 0, 0, 400, 480), c("b", 400, 0, 400, 240), c("d", 400, 240, 400, 240)]
    rest = [x for x in cells if x.id != "a"]
    out, nid = T.fill_hole(rest, (0, 0, 400, 480))
    # b and d together cover a's right edge: the column grows left.
    assert nid is None
    assert boxes(out) == {"b": (0, 0, 800, 240), "d": (0, 240, 800, 240)}
    ok(out)


def test_hole_prefers_the_empty_side_over_a_widget_side() -> None:
    # | w | hole | e |: both sides cover the hole's edge; the empty one grows.
    cells = [c("w", 0, 0, 200, 480), c("e", 600, 0, 200, 480, plugin=None)]
    out, nid = T.fill_hole(cells, (200, 0, 400, 480))
    assert nid is None
    assert boxes(out) == {"w": (0, 0, 200, 480), "e": (200, 0, 600, 480)}


def test_hole_with_no_lined_up_neighbour_becomes_an_empty_cell() -> None:
    # A pinwheel: the middle has no neighbour covering any whole side.
    cells = [
        c("n", 0, 0, 500, 160),
        c("e", 500, 0, 300, 320),
        c("s", 300, 320, 500, 160),
        c("w", 0, 160, 300, 320),
    ]
    out, nid = T.fill_hole(cells, (300, 160, 200, 160))
    assert nid is not None
    added = next(x for x in out if x.id == nid)
    assert T.rect(added) == (300, 160, 200, 160) and added.plugin is None
    ok(out)


def test_hole_never_goes_to_a_skipped_cell() -> None:
    cells = [c("bar", 0, 0, 800, 48), c("b", 0, 48, 400, 432)]
    out, nid = T.fill_hole(cells, (400, 48, 400, 432), skip={"bar"})
    assert nid is None and boxes(out)["bar"] == (0, 0, 800, 48)
    assert boxes(out)["b"] == (0, 48, 800, 432)


# ---------------------------------------------------------------- remove


def test_removing_a_widget_leaves_an_empty_cell() -> None:
    cells = [c("a", 0, 0, 400, 480), c("b", 400, 0, 400, 480)]
    out, msg = T.remove(cells, "a")
    assert boxes(out) == boxes(cells)
    a = out[0]
    assert a.plugin is None and a.options == {} and "empty" in msg.lower()


def test_removing_an_empty_cell_merges_it() -> None:
    cells = [c("a", 0, 0, 400, 480, plugin=None), c("b", 400, 0, 400, 480)]
    out, _ = T.remove(cells, "a")
    assert boxes(out) == {"b": (0, 0, 800, 480)}


def test_removing_an_empty_cell_that_cannot_merge_says_why() -> None:
    cells = [
        c("n", 0, 0, 500, 160),
        c("e", 500, 0, 300, 320),
        c("s", 300, 320, 500, 160),
        c("w", 0, 160, 300, 320),
        c("m", 300, 160, 200, 160, plugin=None),
    ]
    with pytest.raises(T.TilingError, match="stays"):
        T.remove(cells, "m")


# ---------------------------------------------------------------- swap / move


def test_swap_moves_content_and_keeps_boxes() -> None:
    cells = [c("a", 0, 0, 400, 480, plugin="clock"), c("b", 400, 0, 400, 480, plugin="weather")]
    out = T.swap(cells, "a", "b")
    assert boxes(out) == boxes(cells)
    assert (out[0].plugin, out[0].options) == ("weather", {"k": "b"})
    assert (out[1].plugin, out[1].options) == ("clock", {"k": "a"})


def test_show_when_rules_go_with_the_widget() -> None:
    rules = {"match": "all", "rules": [{"kind": "days", "days": [5, 6]}]}
    a = Cell(id="a", plugin="clock", x=0, y=0, w=400, h=480, show_when=rules)
    cells = [a, c("b", 400, 0, 400, 480, plugin="weather")]
    out = T.swap(cells, "a", "b")
    assert out[0].show_when is None
    assert out[1].show_when is not None and out[1].show_when.rules[0].kind == "days"
    # Removing the widget takes its rules too: an empty space is always empty.
    emptied, _ = T.remove(out, "b")
    assert emptied[1].plugin is None and emptied[1].show_when is None


def test_move_beside_splits_the_target_and_fills_the_old_space() -> None:
    # | a | b | c |, drag a onto c's bottom edge.
    cells = [
        c("a", 0, 0, 200, 480, plugin="clock"),
        c("b", 200, 0, 300, 480, plugin="weather"),
        c("d", 500, 0, 300, 480, plugin="todo"),
    ]
    out, where = T.move_beside(cells, "a", "d", "bottom", min_w=48, min_h=29)
    got = boxes(out)
    assert where == "a"
    assert got["d"] == (500, 0, 300, 240)
    assert got["a"] == (500, 240, 300, 240)
    # a's old column went to b, its only neighbour.
    assert got["b"] == (0, 0, 500, 480)
    moved = next(x for x in out if x.id == "a")
    assert moved.plugin == "clock" and moved.options == {"k": "a"}
    ok(out)


def test_move_beside_a_neighbour() -> None:
    cells = [c("a", 0, 0, 400, 480, plugin="clock"), c("b", 400, 0, 400, 480, plugin="weather")]
    out, _ = T.move_beside(cells, "a", "b", "right", min_w=48, min_h=29)
    assert boxes(out) == {"b": (0, 0, 600, 480), "a": (600, 0, 200, 480)}
    ok(out)


def test_move_refuses_the_status_bar_and_itself() -> None:
    cells = [c("bar", 0, 0, 800, 48), c("a", 0, 48, 800, 432)]
    with pytest.raises(T.TilingError):
        T.move_beside(cells, "bar", "a", "left", min_w=48, min_h=29, skip={"bar"})
    with pytest.raises(T.TilingError):
        T.move_beside(cells, "a", "a", "left", min_w=48, min_h=29)


# ---------------------------------------------------------------- duplicate / paste


def test_duplicate_copies_into_the_new_half_on_the_long_side() -> None:
    out, nid = T.duplicate([c("a", 0, 0, 800, 480)], "a", min_w=48, min_h=29)
    assert boxes(out) == {"a": (0, 0, 400, 480), nid: (400, 0, 400, 480)}
    assert out[1].plugin == "clock" and out[1].options == {"k": "a"}
    tall, nid2 = T.duplicate(
        [c("t", 0, 0, 200, 480), c("r", 200, 0, 600, 480)], "t", min_w=48, min_h=29
    )
    assert boxes(tall)[nid2] == (0, 240, 200, 240)


def test_duplicate_refuses_an_empty_cell() -> None:
    with pytest.raises(T.TilingError, match="empty"):
        T.duplicate([c("a", 0, 0, 800, 480, plugin=None)], "a", min_w=48, min_h=29)


def test_paste_replaces_content_only() -> None:
    cells = [c("a", 0, 0, 800, 480, plugin="clock")]
    out = T.paste(cells, "a", {"plugin": "weather", "options": {"z": 1}, "x": 5, "bogus": 1})
    assert T.rect(out[0]) == (0, 0, 800, 480)
    assert out[0].plugin == "weather" and out[0].options == {"z": 1}
