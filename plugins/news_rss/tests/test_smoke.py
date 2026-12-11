"""news_rss: parsing smoke test plus the #178 fetch-fallback ladder.

The widget renders from a patched guarded fetch (no network), and the
fallback unit tests prove a bot-blocked feed reaches the BrowserPool's
Chromium-fingerprint fetch, is skipped during push renders (deadlock
guard), and reports the original urllib error when no pool exists.
"""

from __future__ import annotations

import importlib.util
import urllib.error
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch
from xml.etree import ElementTree as ET

import pytest
from flask.testing import FlaskClient

from app import net_guard

_SPEC = importlib.util.spec_from_file_location(
    "news_rss_server", Path(__file__).resolve().parent.parent / "server.py"
)
assert _SPEC is not None and _SPEC.loader is not None
srv = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(srv)

_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Le Soir</title>
    <item>
      <title>Premier article</title>
      <link>https://example.com/a</link>
      <pubDate>Sat, 01 Aug 2026 09:00:00 GMT</pubDate>
    </item>
    <item>
      <title>Deuxieme article</title>
      <link>https://example.com/b</link>
      <pubDate>Sat, 01 Aug 2026 08:00:00 GMT</pubDate>
    </item>
  </channel>
</rss>"""


_REAL_ASSERT_PUBLIC_URL = net_guard.assert_public_url


@pytest.fixture(autouse=True)
def _no_dns() -> Iterator[None]:
    """The host check resolves the feed's name, and these tests use made-up
    public names, so the lookup is skipped. The blocking tests put the real
    check back (they use literal addresses, which need no lookup)."""
    with patch("app.net_guard.assert_public_url", lambda url: None):
        yield


def _fake_fetch(
    body: bytes = _RSS, seen: dict[str, Any] | None = None, **extra: str
) -> Callable[..., tuple[bytes, dict[str, str]]]:
    """Stands in for ``net_guard.fetch_response``: ``(body, headers)``."""

    def _fetch(url: str, **kwargs: Any) -> tuple[bytes, dict[str, str]]:
        if seen is not None:
            seen.update(kwargs, url=url)
        return body, {"Content-Type": "application/rss+xml", **extra}

    return _fetch


@pytest.mark.parametrize("size", ["xs", "sm", "md", "lg"])
def test_widget_renders(client: FlaskClient, size: str) -> None:
    with patch("app.net_guard.fetch_response", _fake_fetch()):
        resp = client.get(f"/_test/render?plugin=news_rss&size={size}")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'data-plugin="news_rss"' in body
    assert "Premier article" in body


def _http_403(url: str) -> ET.Element:
    # Not a real HTTPError: constructing one without a live fp trips a
    # ResourceWarning at GC, which the suite promotes to an error. The
    # fallback ladder only cares that urllib raised, not the exact type.
    raise urllib.error.URLError("HTTP Error 403: Forbidden")


def test_urllib_success_never_touches_the_pool() -> None:
    pool = MagicMock()
    with (
        patch.object(srv, "_fetch_via_urllib", return_value=ET.fromstring(_RSS)),
        patch.object(srv, "_fetch_via_pool", pool),
    ):
        root = srv._fetch_feed("https://example.com/rss", allow_pool=True)
    assert isinstance(root, ET.Element)
    pool.assert_not_called()


def test_bot_blocked_feed_falls_back_to_the_browser_pool() -> None:
    with (
        patch.object(srv, "_fetch_via_urllib", side_effect=_http_403),
        patch.object(srv, "_fetch_via_pool", return_value=ET.fromstring(_RSS)),
    ):
        root = srv._fetch_feed("https://www.lesoir.be/rss2/2/cible_principale", allow_pool=True)
    assert isinstance(root, ET.Element)
    assert root.find("channel/title").text == "Le Soir"  # type: ignore[union-attr]


def test_push_render_skips_the_pool_to_avoid_deadlock() -> None:
    pool = MagicMock()
    with (
        patch.object(srv, "_fetch_via_urllib", side_effect=_http_403),
        patch.object(srv, "_fetch_via_pool", pool),
    ):
        result = srv._fetch_feed("https://example.com/rss", allow_pool=False)
    assert isinstance(result, str) and "403" in result
    pool.assert_not_called()


def test_missing_pool_reports_the_urllib_error() -> None:
    # No app context here, so the real _fetch_via_pool returns None and
    # the caller surfaces the original urllib failure.
    with patch.object(srv, "_fetch_via_urllib", side_effect=_http_403):
        result = srv._fetch_feed("https://example.com/rss", allow_pool=True)
    assert isinstance(result, str) and "403" in result


def test_urllib_request_is_browser_shaped() -> None:
    seen: dict[str, Any] = {}
    with patch("app.net_guard.fetch_response", _fake_fetch(seen=seen)):
        srv._fetch_via_urllib("https://example.com/rss")
    ua = seen["headers"].get("User-Agent", "")
    assert ua.startswith("Mozilla/5.0")
    assert "tesserae" not in ua.lower()


# -- article preview excerpts (discussion #194) ---------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        # Plain text passes straight through.
        ("An outage caused delays.", "An outage caused delays."),
        # CDATA-wrapped markup: tags out, entities decoded.
        (
            "<p>Le gouvernement <b>f&eacute;d&eacute;ral</b> pr&eacute;cise.</p>",
            "Le gouvernement fédéral précise.",
        ),
        # Markup that arrived escaped rather than CDATA-wrapped.
        ("&lt;p&gt;Escaped markup&lt;/p&gt;", "Escaped markup"),
        # Stripping an inline tag must not strand punctuation.
        ('Read it at <a href="https://x.test">Ars</a>.', "Read it at Ars."),
        # Nothing to show.
        ("", ""),
        ("   \n  ", ""),
        # A bare tracking pixel leaves no prose.
        ('<img src="https://t.test/p.gif" width="1" height="1">', ""),
    ],
)
def test_clean_excerpt_shapes(raw: str, expected: str) -> None:
    assert srv._clean_excerpt(raw) == expected


def test_clean_excerpt_drops_link_dump_descriptions() -> None:
    """Some feeds put navigation in the description rather than prose (Hacker
    News ships "Article URL: ... Comments URL: ..."). Stripped of markup those
    read as two bare URLs, which is worse on a panel than no excerpt at all."""
    hn = (
        '<p>Article URL: <a href="https://example.com/x">https://example.com/x</a></p>'
        '<p>Comments URL: <a href="https://news.ycombinator.com/item?id=1">'
        "https://news.ycombinator.com/item?id=1</a></p>"
    )
    assert srv._clean_excerpt(hn) == ""


def test_clean_excerpt_caps_full_text_feeds() -> None:
    """A full-text feed puts whole articles in the description. The panel shows
    a couple of lines, so the rest is payload we never render."""
    out = srv._clean_excerpt("mot " * 500)
    assert len(out) <= srv.EXCERPT_MAX_CHARS + 1  # +1 for the ellipsis
    assert out.endswith("…")


def test_rss_and_atom_items_carry_excerpts() -> None:
    """Both feed formats expose a preview: RSS from <description>, Atom from
    <summary> falling back to <content>."""
    rss = ET.fromstring(
        b"""<rss version="2.0"><channel><title>F</title>
        <item><title>T</title><link>https://e.test/a</link>
        <description>&lt;p&gt;Une phrase de r\xc3\xa9sum\xc3\xa9.&lt;/p&gt;</description></item>
        </channel></rss>"""
    )
    _, items = srv._slim_rss(rss, 5)
    assert items[0]["excerpt"] == "Une phrase de résumé."

    atom = ET.fromstring(
        b"""<feed xmlns="http://www.w3.org/2005/Atom"><title>F</title>
        <entry><title>T</title><link href="https://e.test/a"/>
        <content>Contenu de repli.</content></entry></feed>"""
    )
    _, items = srv._slim_atom(atom, 5)
    assert items[0]["excerpt"] == "Contenu de repli."


def test_items_without_a_description_still_parse() -> None:
    """The pre-existing fixture has no description elements at all."""
    root = ET.fromstring(_RSS)
    _, items = srv._slim_rss(root, 5)
    assert [i["excerpt"] for i in items] == ["", ""]
    assert items[0]["title"] == "Premier article"


# -- non-feed responses -----------------------------------------------------


def test_html_block_page_reports_a_cause_not_a_parser_error() -> None:
    """A feed that intermittently answers with a challenge or error page used
    to surface the raw "not well-formed (invalid token): line 1, column 0",
    which describes the symptom and gives the operator nothing to act on."""
    with pytest.raises(srv.FeedNotXML) as excinfo:
        srv._parse_feed(b"<!DOCTYPE html><html><body>Access denied</body></html>")
    assert "web page instead of XML" in str(excinfo.value)


def test_html_detected_by_content_type_too() -> None:
    with pytest.raises(srv.FeedNotXML) as excinfo:
        srv._parse_feed(b"nonsense that is not xml", "text/html; charset=utf-8")
    assert "web page instead of XML" in str(excinfo.value)


def test_empty_response_says_so() -> None:
    with pytest.raises(srv.FeedNotXML) as excinfo:
        srv._parse_feed(b"   \n ")
    assert "empty response" in str(excinfo.value)


def test_malformed_xml_still_reports_the_parser_detail() -> None:
    with pytest.raises(srv.FeedNotXML) as excinfo:
        srv._parse_feed(b"<rss><channel><title>Unclosed")
    assert "isn't valid XML" in str(excinfo.value)


def test_non_feed_body_surfaces_the_friendly_message_to_the_cell() -> None:
    """The message the operator sees is the explanation, not "FeedNotXML: ..."."""

    def _html(url: str) -> ET.Element:
        raise srv.FeedNotXML("The feed returned an empty response.")

    with patch.object(srv, "_fetch_via_urllib", _html):
        result = srv._fetch_feed("https://example.com/rss", allow_pool=False)
    assert result == "The feed returned an empty response."


# -- compressed responses (#212) -----------------------------------------


def test_a_gzipped_feed_parses() -> None:
    """A CDN that gzips regardless of what the request asked for.

    Nothing on the fetch path decompresses, so before the fix the XML parser
    was handed gzip bytes and blamed the feed: "not well-formed (invalid
    token): line 1, column 0". The reporter's feed only rendered when a
    preview happened to warm the cache through the Chromium fallback, which
    decompresses natively.
    """
    import gzip

    fetch = _fake_fetch(gzip.compress(_RSS), **{"Content-Encoding": "gzip"})
    with patch("app.net_guard.fetch_response", fetch):
        root = srv._fetch_via_urllib("https://example.com/rss")
    assert root.tag == "rss"
    _title, items = srv._slim_rss(root, 2)
    assert [i["title"] for i in items] == ["Premier article", "Deuxieme article"]


def test_the_request_asks_for_no_compression() -> None:
    """Decoding is the safety net; not being sent compression in the first
    place is the fix. A server that honours this hands back plain XML."""
    seen: dict[str, Any] = {}
    with patch("app.net_guard.fetch_response", _fake_fetch(seen=seen)):
        srv._fetch_via_urllib("https://example.com/rss")
    assert seen["headers"].get("Accept-Encoding") == "identity"


# -- the feed URL is user-chosen, so it goes through the SSRF guard --------


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8765/api/pages",
        "http://192.168.1.10/feed.xml",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/feed",
        "file:///etc/passwd",
        "ftp://198.51.100.7/feed.xml",
    ],
)
def test_a_private_or_non_http_feed_url_is_refused_before_any_fetch(url: str) -> None:
    urllib_fetch, pool = MagicMock(), MagicMock()
    with (
        patch("app.net_guard.assert_public_url", _REAL_ASSERT_PUBLIC_URL),
        patch("app.net_guard.fetch_response", urllib_fetch),
        patch.object(srv, "_fetch_via_pool", pool),
    ):
        result = srv._fetch_feed(url, allow_pool=True)
    assert isinstance(result, str) and "isn't allowed" in result
    urllib_fetch.assert_not_called()
    pool.assert_not_called()


def test_a_redirect_to_a_private_host_is_not_retried_through_the_pool() -> None:
    from app.net_guard import BlockedURLError

    pool = MagicMock()
    with (
        patch("app.net_guard.fetch_response", side_effect=BlockedURLError("blocked host")),
        patch.object(srv, "_fetch_via_pool", pool),
    ):
        result = srv._fetch_feed("https://example.com/rss", allow_pool=True)
    assert isinstance(result, str) and "isn't allowed" in result
    pool.assert_not_called()


def test_the_pool_fetch_is_public_only() -> None:
    """Chromium follows redirects itself, so the request has to say that every
    hop must be public; a refusal there reads the same as one from urllib."""
    from flask import Flask

    from app.net_guard import BlockedURLError

    pool = MagicMock()
    pool.fetch_text.side_effect = BlockedURLError("blocked host")
    app = Flask(__name__)
    app.config["BROWSER_POOL"] = pool
    with app.app_context(), patch.object(srv, "_fetch_via_urllib", side_effect=_http_403):
        result = srv._fetch_feed("https://example.com/rss", allow_pool=True)
    (request,) = pool.fetch_text.call_args.args
    assert request.allow_local is False
    assert isinstance(result, str) and "isn't allowed" in result


def test_the_feed_fetch_is_capped_and_guarded() -> None:
    seen: dict[str, Any] = {}
    with patch("app.net_guard.fetch_response", _fake_fetch(seen=seen)):
        srv._fetch_via_urllib("https://example.com/rss")
    assert seen["max_bytes"] == srv.FEED_MAX_BYTES
    assert "allow_local" not in seen  # the guard's default is public-only


@pytest.mark.parametrize("setting_val", [False, "false"])
def test_pool_fetch_skipped_when_keep_browser_warm_is_off(
    tmp_path: Path, setting_val: object
) -> None:
    from flask import Flask

    from app.state.settings_store import SettingsStore

    pool = MagicMock()
    store = SettingsStore(tmp_path / "settings.json")
    store.update_section("app", {"keep_browser_warm": setting_val})

    app = Flask(__name__)
    app.config["BROWSER_POOL"] = pool
    app.config["SETTINGS_STORE"] = store

    with app.app_context():
        assert srv._fetch_via_pool("https://example.com/rss") is None
        with patch.object(srv, "_fetch_via_urllib", side_effect=_http_403):
            result = srv._fetch_feed("https://example.com/rss", allow_pool=True)

    pool.fetch_text.assert_not_called()
    assert isinstance(result, str) and "403" in result
