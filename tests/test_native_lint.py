"""Warnings about a native scene (app/native_lint.py), and the guide kept level
with the renderer's own reference."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import pytest

from app import native_guide
from app.native_lint import scene_warnings
from app.native_scene_keys import ANY_NODE_KEYS, NODE_KEYS

ICONS = frozenset({"play", "pause", "speaker-high", "heart", "fan"})


def _scene(root: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "scene": 0,
        "pages": [
            {"id": "music", "title": "Music", "root": root},
            {"id": "lamp", "root": {"type": "space"}},
        ],
        "data": {"track": "x", "playing": True},
        "actions": {"m.play": {"set": "playing"}},
        **extra,
    }


def test_a_clean_scene_has_nothing_to_say() -> None:
    scene = _scene(
        {
            "type": "card",
            "label": "Kitchen",
            "icon": "speaker-high",
            "children": [
                {"type": "text", "bind": "track", "style": "title", "id": "title"},
                {
                    "type": "key",
                    "icon": "play",
                    "icon_on": "pause",
                    "bind": "playing",
                    "action": "m.play",
                },
                {
                    "type": "box",
                    "opens": "lamp",
                    "fill": "@cover.page",
                    "x": 0,
                    "y": 0,
                    "w": 10,
                    "h": 10,
                },
                {"type": "each", "bind": "track", "item": {"type": "text", "bind": "$.title"}},
                {"type": "line", "points": [[0, 0], [1, 1]], "spin": {"bind": "playing"}},
            ],
        },
        sources={"cover": {"palette": {"ha": "media_player.x"}}},
    )
    assert scene_warnings(scene, ICONS) == []


def test_each_warning_names_the_page_the_node_and_the_problem() -> None:
    scene = _scene(
        {
            "type": "row",
            "children": [
                {"type": "icon", "icon": "speeker"},
                {"type": "text", "bind": "trak", "colour": "#FFFFFF"},
                {"type": "key", "icon": "play", "action": "m.paly"},
                {"type": "box", "opens": "lmap"},
                {"type": "texte"},
                {"type": "line", "points": [[0, 0], [1, 1]], "spin": {"period": 1000}},
                {"type": "icon", "icon": "fan", "motion": "wobble"},
            ],
        }
    )
    got = scene_warnings(scene, ICONS | {"speaker"})
    assert got == [
        'page[0] "Music" > row > icon[0]: unknown icon "speeker" (did you mean "speaker"?)',
        'page[0] "Music" > row > text[1]: unknown key "colour" on a text: it is ignored (did you mean "color"?)',
        'page[0] "Music" > row > text[1]: bind "trak" names no value: it is in neither "data" nor '
        '"sources", and nothing in the scene sets it (did you mean "track"?)',
        'page[0] "Music" > row > key[2]: action "m.paly" names no action in "actions" (did you mean "m.play"?)',
        'page[0] "Music" > row > box[3]: opens "lmap" names no page (did you mean "lamp"?)',
        'page[0] "Music" > row > texte[4]: unknown type "texte": the node is left out (did you mean "text"?)',
        'page[0] "Music" > row > line[5]: spin has no "bind": it turns only while that value is on, so it '
        "never turns (and a line with such a spin is not drawn at all); for a turn that never stops use "
        '"motion": "spin"',
        'page[0] "Music" > row > icon[6]: motion "wobble" is no motion kind: one of spin, pulse, beat, '
        "swing, shake, bounce, float",
    ]


def test_what_the_glass_sets_itself_counts_as_a_value() -> None:
    """A do, a put, a timer's key, a field's text and a server-held key are
    values even with no data or source; "_" keys are the server's."""
    scene = _scene(
        {
            "type": "col",
            "children": [
                {"type": "box", "do": {"set": "tab", "to": "a"}},
                {"type": "text", "bind": "tab"},
                {"type": "box", "put": "picked", "from": "track", "opens": "lamp"},
                {"type": "text", "bind": "picked.title"},
                {"type": "timer", "key": "tea"},
                {"type": "text", "bind": "tea.left", "when": "tea.done"},
                {"type": "entry", "bind": "typed"},
                {"type": "text", "bind": "_sys"},
            ],
        }
    )
    assert scene_warnings(scene, ICONS) == []


def test_the_document_and_its_alerts_and_keys_are_checked() -> None:
    scene = _scene(
        {"type": "space"},
        alerts=[{"while": "bell", "icon": "bel", "opens": "porch", "action": "nope"}],
        keys={"left": {"page": "prev"}, "right": {"page": "nowhere"}},
        rest={"page": "clock", "wake": "motion"},
        colours={},
    )
    got = scene_warnings(scene, ICONS | {"bell"})
    assert 'document: unknown key "colours": it is ignored' in got[0]
    joined = "\n".join(got)
    assert 'document: rest.wake "motion" names no value' in joined
    assert 'document: rest.page "clock" names no page' in joined
    assert 'alerts[0]: while "bell" names no value' in joined
    assert 'alerts[0]: unknown icon "bel"' in joined
    assert 'alerts[0]: opens "porch" names no page' in joined
    assert 'alerts[0]: action "nope" names no action' in joined
    assert 'keys.right: page "nowhere" names no page' in joined
    assert "keys.left" not in joined


def test_the_known_mistakes_get_a_hint() -> None:
    scene = _scene(
        {"type": "col", "children": [{"type": "bar", "radius": 4}, {"type": "image", "radius": 8}]}
    )
    got = scene_warnings(scene, ICONS)
    assert got[0].endswith('a bar\'s ends are always round ("ends": "square" on a newer renderer)')
    assert got[1].endswith("to round a picture, put it in a box with radius and clip: true")


def test_a_scene_of_any_shape_is_passed_over_not_refused() -> None:
    for odd in (
        None,
        [],
        "x",
        {"pages": "no"},
        {"pages": [None, {"root": 3}, {"root": {"children": 4}}]},
    ):
        assert isinstance(scene_warnings(odd, ICONS), list)


def test_a_flood_of_warnings_is_cut_short() -> None:
    scene = _scene(
        {"type": "row", "children": [{"type": "icon", "icon": f"no-{i}"} for i in range(300)]}
    )
    got = scene_warnings(scene, ICONS)
    assert len(got) == 201
    assert got[-1] == "... and 100 more warnings"


def test_the_server_icon_list_is_the_one_used() -> None:
    from app.native_lint import known_icons

    assert {"house", "lightbulb", "speaker-high"} <= known_icons()
    assert len(known_icons()) > 1000


# -- the guide and the renderer's reference ------------------------------------


def _scene_md() -> Path | None:
    """The renderer's SCENE.md, when a checkout of tesserae-native is beside
    this one (TESSERAE_NATIVE names another)."""
    here = Path(__file__).resolve().parents[1]
    for root in (os.environ.get("TESSERAE_NATIVE"), here.parent / "tesserae-native"):
        if root and (Path(root) / "docs" / "SCENE.md").exists():
            return Path(root) / "docs" / "SCENE.md"
    return None


def _md_types(text: str) -> set[str]:
    """The node types SCENE.md's "| Type | Keys | ..." tables name."""
    found: set[str] = set()
    in_table = False
    for line in text.splitlines():
        if line.startswith("| Type |"):
            in_table = True
            continue
        if not line.startswith("|"):
            in_table = False
            continue
        if in_table:
            first = line.strip("|").split("|")[0]
            found.update(re.findall(r"`([a-z]+)`", first))
    return found


def _in_guide(kind: str) -> bool:
    guide = native_guide.GUIDE
    if kind in ("row", "col") and re.search(r"(?m)^\s+row / col\b", guide):
        return True
    return bool(re.search(rf"(?m)^\s+{kind}\b", guide)) or f'"type": "{kind}"' in guide


def test_every_type_the_renderer_draws_is_in_the_guide() -> None:
    missing = sorted(k for k in NODE_KEYS if not _in_guide(k))
    assert missing == []


def test_the_guide_covers_what_an_agent_kept_getting_wrong() -> None:
    guide = native_guide.GUIDE
    for words in (
        '"blink"',
        '"drift"',
        '"smooth"',
        '"back": false',
        "swells to 14% larger",
        "LINE IS NOT DRAWN AT ALL",
        "TOP of the text's height",
        "fits the card's WIDTH only",
        '"radius" does nothing on a bar',
        "stands up and fills from the foot",
        "A stack also stands in a free box",
        '"is" may be any JSON value, a string included',
        "frames=",
        "patch_native_scene",
        "it is for tools only",
        "do not wake a sleeping paper screen",
    ):
        assert words in guide, words


def test_the_key_table_and_the_guide_hold_every_type_scene_md_names() -> None:
    """A type the renderer documents and the validator does not know would be
    warned about as unknown; one the guide leaves out is one no agent uses."""
    path = _scene_md()
    if path is None:
        pytest.skip("no tesserae-native checkout beside this one")
    types = _md_types(path.read_text(encoding="utf-8"))
    assert len(types) > 30, "SCENE.md's node tables have moved: update _md_types"
    assert sorted(types - set(NODE_KEYS)) == []
    assert sorted(t for t in types if not _in_guide(t)) == []


def test_any_node_keys_are_never_per_type_warnings() -> None:
    for kind in NODE_KEYS:
        node = {"type": kind, **{k: None for k in ANY_NODE_KEYS if k != "type"}}
        warned = [w for w in scene_warnings(_scene(node), ICONS) if "unknown key" in w]
        assert warned == [], kind


def test_a_bar_with_a_thumb_is_not_warned_about() -> None:
    from app.native_lint import scene_warnings

    scene = {
        "scene": 0,
        "data": {"level": 30},
        "pages": [
            {
                "id": "a",
                "root": {
                    "type": "box",
                    "children": [
                        {
                            "type": "bar",
                            "bind": "level",
                            "x": 0,
                            "y": 0,
                            "w": 200,
                            "h": 10,
                            "thumb": {"w": 12, "h": 12, "fill": "#FFFFFF", "radius": 2},
                        }
                    ],
                },
            }
        ],
    }
    assert scene_warnings(scene) == []
