"""The native-screen tools' own handling: a scene read from a file, a scene
written to one, a patch, and a preview over time with its words beside it."""

from __future__ import annotations

import asyncio
import json
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

import tesserae_mcp as bridge


def _tool(name: str) -> Any:
    return bridge.build_server()._tool_manager.get_tool(name)


def _headers(**h: str) -> Message:
    m = Message()
    for k, v in h.items():
        m[k.replace("_", "-")] = v
    return m


def test_a_scene_path_is_read_by_the_bridge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = {"scene": 0, "pages": [{"id": "a", "root": {"type": "space"}}]}
    path = tmp_path / "s.json"
    path.write_text(json.dumps(scene))
    sent: list[Any] = []

    def fake(method: str, p: str, body: Any = None) -> tuple[int, bytes, str]:
        sent.append((method, p, body))
        return 200, b'{"ok": true, "warnings": []}', "application/json"

    tool = _tool("set_native_scene")
    monkeypatch.setattr(bridge, "_request", fake)
    out = asyncio.run(tool.fn(device_id="d", scene_path=str(path), enabled=True))
    assert out["ok"] is True
    assert sent == [("PUT", "/native/d/scene", {"scene": scene, "enabled": True})]


def test_a_bad_scene_path_is_said_plainly(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="cannot read scene_path"):
        bridge._scene_from(None, str(tmp_path / "missing.json"))
    (tmp_path / "x.json").write_text("{not json")
    with pytest.raises(RuntimeError, match="is not JSON"):
        bridge._scene_from(None, str(tmp_path / "x.json"))
    (tmp_path / "l.json").write_text("[1]")
    with pytest.raises(RuntimeError, match="not a scene object"):
        bridge._scene_from(None, str(tmp_path / "l.json"))
    with pytest.raises(RuntimeError, match="not both"):
        bridge._scene_from({}, str(tmp_path / "l.json"))
    assert bridge._scene_from({"a": 1}, "") == {"a": 1}


def test_get_can_write_the_scene_to_a_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scene = {"scene": 0, "pages": [{"id": "a", "root": {"type": "space"}}]}
    reply = json.dumps({"scene": scene, "panel": "main", "enabled": False}).encode()
    tool = _tool("get_native_scene")
    monkeypatch.setattr(bridge, "_request", lambda *a, **k: (200, reply, "application/json"))
    target = tmp_path / "out" / "scene.json"
    out = asyncio.run(tool.fn(device_id="d", save_path=str(target)))
    assert "scene" not in out and out["scene_path"] == str(target)
    assert json.loads(target.read_text()) == scene
    assert out["scene_bytes"] == len(json.dumps(scene, indent=2).encode())


def test_a_patch_sends_only_what_it_was_given(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[Any] = []

    def fake(method: str, p: str, body: Any = None) -> tuple[int, bytes, str]:
        sent.append((method, p, body))
        return 200, b'{"ok": true, "patched": "x"}', "application/json"

    tool = _tool("patch_native_scene")
    monkeypatch.setattr(bridge, "_request", fake)
    asyncio.run(tool.fn(device_id="d", node_id="lamp", merge={"label": "Hall"}))
    asyncio.run(
        tool.fn(device_id="d", page=0, replace={"id": "a", "root": {"type": "space"}}, panel="p2")
    )
    assert sent == [
        ("PATCH", "/native/d/scene", {"node_id": "lamp", "merge": {"label": "Hall"}}),
        (
            "PATCH",
            "/native/d/scene",
            {"page": 0, "replace": {"id": "a", "root": {"type": "space"}}, "panel": "p2"},
        ),
    ]


def test_a_preview_over_time_carries_its_words(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[Any] = []

    def fake(method: str, p: str, body: Any = None) -> tuple[int, bytes, Message]:
        sent.append(body)
        return (
            200,
            b"\x89PNG",
            _headers(
                Content_Type="image/png",
                X_Scene_Warnings=json.dumps(['page[0] "a" > icon: unknown icon "x"']),
                X_Scene_Warning_Count="1",
                X_Motion_Regions="[[1, 2, 3, 4]]",
            ),
        )

    tool = _tool("render_native_preview")
    monkeypatch.setattr(bridge, "_open", fake)
    out = asyncio.run(
        tool.fn(device_id="d", scene={"pages": []}, frames=4, span_ms=1500, mark=False)
    )
    assert sent == [
        {"page": 0, "scene": {"pages": []}, "frames": 4, "span_ms": 1500, "mark": False}
    ]
    picture, words = out
    assert picture.data == b"\x89PNG"
    assert "Scene warnings (1;" in words and 'unknown icon "x"' in words
    assert "[1, 2, 3, 4]" in words


def test_a_plain_preview_is_the_picture_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[Any] = []

    def fake(method: str, p: str, body: Any = None) -> tuple[int, bytes, Message]:
        sent.append(body)
        return 200, b"\x89PNG", _headers(Content_Type="image/png")

    tool = _tool("render_native_preview")
    monkeypatch.setattr(bridge, "_open", fake)
    out = asyncio.run(tool.fn(device_id="d"))
    assert sent == [{"page": 0}]
    assert out.data == b"\x89PNG"


def test_nothing_moving_is_said(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "Nothing moved" in bridge._native_notes(_headers(X_Motion_Regions="[]"))
    assert bridge._native_notes(_headers()) == ""
