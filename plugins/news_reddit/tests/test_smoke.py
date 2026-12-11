"""Smoke test, news_reddit parses Reddit's Atom feed, no network."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from flask.testing import FlaskClient

_ATOM = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>programming</title>
  <entry>
    <title>First post about Rust</title>
    <link href="https://www.reddit.com/r/programming/comments/aaa/first/"/>
    <author><name>/u/alice</name></author>
    <published>2026-05-30T01:00:00+00:00</published>
  </entry>
  <entry>
    <title>Second post about Go</title>
    <link href="https://www.reddit.com/r/programming/comments/bbb/second/"/>
    <author><name>/u/bob</name></author>
    <updated>2026-05-30T02:00:00+00:00</updated>
  </entry>
</feed>"""


class _FakeResp:
    def read(self) -> bytes:
        return _ATOM

    def __enter__(self) -> _FakeResp:
        return self

    def __exit__(self, *a: object) -> bool:
        return False


@pytest.mark.parametrize("size", ["xs", "sm", "md", "lg"])
def test_widget_renders(client: FlaskClient, size: str) -> None:
    with patch("urllib.request.urlopen", return_value=_FakeResp()):
        resp = client.get(f"/_test/render?plugin=news_reddit&size={size}")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'data-plugin="news_reddit"' in body
    # Title + author from the fake feed land in the cell's embedded data.
    assert "First post about Rust" in body
    assert "alice" in body


@pytest.mark.parametrize("setting_val", [False, "false"])
def test_pool_fetch_skipped_when_keep_browser_warm_is_off(
    tmp_path: Path, setting_val: object
) -> None:
    import importlib.util

    from flask import Flask

    from app.state.settings_store import SettingsStore

    spec = importlib.util.spec_from_file_location(
        "news_reddit_server", Path(__file__).resolve().parent.parent / "server.py"
    )
    assert spec is not None and spec.loader is not None
    srv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(srv)

    pool = MagicMock()
    store = SettingsStore(tmp_path / "settings.json")
    store.update_section("app", {"keep_browser_warm": setting_val})

    app = Flask(__name__)
    app.config["BROWSER_POOL"] = pool
    app.config["SETTINGS_STORE"] = store

    with app.app_context():
        assert srv._fetch_via_pool("https://www.reddit.com/r/programming/.rss") is None

    pool.fetch_text.assert_not_called()
