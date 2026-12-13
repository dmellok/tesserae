"""The kept agent log: what is written, how it reads back as runs and
numbers, and that the Agent page shows it (app/agent_log.py)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from app import agent_log
from app.main import REPO_ROOT, create_app


@pytest.fixture
def app(tmp_path: Path) -> Flask:
    a = create_app(
        testing=False,
        data_root=tmp_path,
        plugins_dir=REPO_ROOT / "plugins",
        renderers_dir=REPO_ROOT / "renderers",
        devices_dir=REPO_ROOT / "devices",
    )
    a.config["TESTING"] = True
    a.config["SETTINGS_STORE"].patch_section("experiments", {"mcp": True, "composer": True})
    return a


def _step(t: float, label: str = "Add element", **more: Any) -> dict[str, Any]:
    return {
        "t": t,
        "k": "step",
        "ep": "x",
        "label": label,
        "kind": "build",
        "ok": True,
        "tok": 100,
        **more,
    }


def test_entries_group_into_runs_by_a_gap_of_quiet() -> None:
    entries = [
        _step(1000.0, name="Kitchen", url="/k"),
        _step(1005.0),
        _step(1006.0),
        {"t": 1010.0, "k": "note", "text": "bigger clock"},
        _step(1020.0, label="Push to panel", ok=False),
        _step(2000.0, label="List devices", kind="probe"),
    ]
    newest, first = agent_log.runs(entries)
    assert newest["calls"] == 1 and newest["name"] == ""
    assert first["calls"] == 4 and first["errors"] == 1 and first["notes"] == 1
    assert first["name"] == "Kitchen" and first["url"] == "/k" and first["seconds"] == 20
    assert first["tokens"] == 400
    # The same call three times running is one line that says so.
    assert [(line["who"], line.get("n")) for line in first["lines"]] == [
        ("step", 3),
        ("you", None),
        ("step", 1),
    ]


def test_numbers_count_the_week_and_the_month() -> None:
    day = 86400.0
    # Noon by this machine's own clock: the days are counted in local time,
    # and a moment near midnight is yesterday in one zone and today in another.
    now = time.mktime((2026, 12, 1, 12, 0, 0, 0, 0, -1))
    entries = [
        _step(now - 20 * day, name="Old"),
        _step(now - 2 * day, name="Kitchen"),
        _step(now - 2 * day + 10, name="Kitchen", ok=False),
        _step(now - 60, label="Write canvas", name="Hall"),
    ]
    got = agent_log.stats(entries, now=now)
    assert got["week"]["calls"] == 3 and got["week"]["runs"] == 2 and got["week"]["errors"] == 1
    assert got["week"]["built"] == 2 and got["month"]["built"] == 3 and got["month"]["calls"] == 4
    assert got["top"][0] == {"label": "Add element", "calls": 3}
    assert len(got["days"]) == 14 and got["days"][-1]["calls"] == 1


def test_the_file_is_kept_and_read_back(tmp_path: Path) -> None:
    path = tmp_path / "agent" / "log.jsonl"
    log = agent_log.AgentLog(lambda: path)
    log.write({"k": "note", "text": "hello"})
    with path.open("a") as out:
        out.write("not json\n")
    again = agent_log.AgentLog(lambda: path)
    assert [e["text"] for e in again.entries()] == ["hello"]
    again.clear()
    assert again.entries() == [] and not path.exists()


def test_calls_notes_and_what_the_agent_says_reach_the_page(app: Flask) -> None:
    client = app.test_client()
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    made = client.post("/api/mcp/pages", json={"name": "Kitchen", "w": 800, "h": 480})
    assert made.status_code == 200
    said = client.post(
        "/api/mcp/say",
        json={"text": "Laying the weather across the top.", "asked": "A kitchen board"},
    )
    assert said.status_code == 200
    assert client.post("/api/mcp/say", json={"text": "  "}).status_code == 422
    assert client.post("/agent/note", json={"text": "make the clock bigger"}).get_json()["queued"]

    kinds = [e["k"] for e in app.config["AGENT_LOG"].entries()]
    assert kinds == ["step", "say", "note"]
    step = app.config["AGENT_LOG"].entries()[0]
    assert step["name"] == "Kitchen" and step["url"].endswith(made.get_json()["id"])

    page = client.get("/agent").get_data(as_text=True)
    assert "Numbers" in page and "tool calls" in page
    assert "Laying the weather across the top." in page and "A kitchen board" in page
    assert "make the clock bigger" in page and "Create dashboard" in page

    assert client.post("/agent/log/clear").status_code == 302
    assert app.config["AGENT_LOG"].entries() == []
    assert "Nothing kept yet" in client.get("/agent").get_data(as_text=True)
