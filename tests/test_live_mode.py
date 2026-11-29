"""Live mode (the experimental ``live`` feature switch).

``/compose/<id>?live=1`` serves the same composition to a browser that stays on
it; ``?live=data`` is the poll that brings fresh data. These lock the switch,
the two responses, and the revision that tells an open page to reload.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from app.main import REPO_ROOT, create_app


@pytest.fixture
def app(tmp_path: Path) -> Flask:
    a = create_app(
        testing=False,
        data_root=tmp_path,
        plugins_dir=REPO_ROOT / "plugins",
        renderers_dir=REPO_ROOT / "renderers",
    )
    a.config["TESTING"] = True
    return a


def _canvas(client: Any, els: list[dict[str, Any]]) -> str:
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    cid: str = client.post("/pages/canvas/new").location.rsplit("/", 1)[1]
    client.post(f"/pages/canvas/c/{cid}/save", json={"els": els})
    return cid


_CODE = {
    "id": "c1",
    "kind": "code",
    "html": "<p id='t'></p>",
    "js": "ctx.onData(function (d) {});",
    "x": 0,
    "y": 0,
    "w": 200,
    "h": 100,
}


def test_live_is_off_by_default(app: Flask) -> None:
    client = app.test_client()
    cid = _canvas(client, [_CODE])
    assert client.get(f"/compose/{cid}?live=1").status_code == 404
    assert client.get(f"/compose/{cid}?live=data").status_code == 404
    # The ordinary composition is untouched by the switch.
    body = client.get(f"/compose/{cid}").get_data(as_text=True)
    assert "live.js" not in body and "__TESSERAE_LIVE" not in body


def test_live_page_carries_the_script_and_config(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TESSERAE_EXPERIMENT_LIVE", "1")
    client = app.test_client()
    cid = _canvas(client, [_CODE])
    body = client.get(f"/compose/{cid}?live=1").get_data(as_text=True)
    assert "live.js" in body and "window.__TESSERAE_LIVE" in body
    assert '"interval": 30' in body
    # Out-of-range intervals are clamped, never trusted.
    assert '"interval": 5' in client.get(f"/compose/{cid}?live=1&interval=1").get_data(as_text=True)
    assert '"interval": 30' in client.get(f"/compose/{cid}?live=1&interval=x").get_data(
        as_text=True
    )
    # A push render is a frame for a panel: live never applies to it.
    pushed = client.get(f"/compose/{cid}?live=1&for_push=1").get_data(as_text=True)
    assert "live.js" not in pushed


def test_live_data_answers_with_revision_and_elements(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TESSERAE_EXPERIMENT_LIVE", "1")
    client = app.test_client()
    cid = _canvas(client, [_CODE])
    resp = client.get(f"/compose/{cid}?live=data")
    assert resp.status_code == 200 and resp.mimetype == "application/json"
    assert "no-store" in resp.headers["Cache-Control"]
    payload = resp.get_json()
    assert [e["id"] for e in payload["els"]] == ["c1"]
    el = payload["els"][0]
    assert el["kind"] == "code" and el["el"]["js"] == _CODE["js"]
    # The page was served the same revision the poll reports.
    page = client.get(f"/compose/{cid}?live=1").get_data(as_text=True)
    assert f'"rev": "{payload["rev"]}"' in page
    # Same dashboard, same revision; an edit moves it.
    assert client.get(f"/compose/{cid}?live=data").get_json()["rev"] == payload["rev"]
    client.post(f"/pages/canvas/c/{cid}/save", json={"els": [{**_CODE, "w": 240}]})
    assert client.get(f"/compose/{cid}?live=data").get_json()["rev"] != payload["rev"]


def test_code_sandbox_offers_on_data(app: Flask) -> None:
    """decorate.js gives every code element ctx.onData and ctx.live."""
    src = (REPO_ROOT / "static" / "panels" / "decorate.js").read_text()
    assert "window.ctx.onData=function" in src
    assert "live: !!window.__TESSERAE_LIVE" in src
