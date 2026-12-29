"""Strict browser contexts use checked connections. All origins here are local fixtures."""

from __future__ import annotations

import asyncio
import os
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from app import net_guard, render_network, renderer


def test_dial_uses_only_checked_addresses(monkeypatch):
    checked = Mock(return_value=["2001:db8::1", "192.0.2.1"])
    dial = AsyncMock(side_effect=[OSError(), ("reader", "writer")])
    monkeypatch.setattr(net_guard, "resolve_checked", checked)
    monkeypatch.setattr(asyncio, "open_connection", dial)
    assert asyncio.run(render_network._connect("page.example", 443)) == ("reader", "writer")
    checked.assert_called_once_with("page.example", 443, allow_local=False)
    assert [call.args for call in dial.await_args_list] == [
        ("2001:db8::1", 443),
        ("192.0.2.1", 443),
    ]
    assert all(call.kwargs["flags"] == socket.AI_NUMERICHOST for call in dial.await_args_list)


def test_denied_resolution_never_dials(monkeypatch):
    dial = AsyncMock()
    monkeypatch.setattr(asyncio, "open_connection", dial)
    monkeypatch.setattr(net_guard, "resolve_checked", Mock(side_effect=net_guard.BlockedURLError()))
    with pytest.raises(net_guard.BlockedURLError):
        asyncio.run(render_network._connect("page.example", 443))
    dial.assert_not_called()


def test_proxy_start_failure_cannot_open_a_direct_context(monkeypatch):
    browser = Mock()
    monkeypatch.setattr(asyncio, "start_server", AsyncMock(side_effect=OSError("unavailable")))
    with pytest.raises(OSError, match="unavailable"):
        renderer._fetch_one(
            browser, renderer.FetchRequest(url="https://page.example", allow_local=False)
        )
    browser.new_context.assert_not_called()


def test_context_connections_and_operator_render(monkeypatch):
    hits = []
    connections = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append((self.headers["Host"], self.path))
            if self.path == "/start":
                self.send_response(302)
                self.send_header("Location", f"http://page.example:{port}/page")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            if self.path == "/page":
                self.wfile.write(f'<img src="http://asset.example:{port}/asset">'.encode())
            else:
                self.wfile.write(b"ok")

    def fixture_address(host, port=None, *, allow_local=False):
        assert not allow_local
        if host not in {"start.example", "page.example", "asset.example"} or port not in (
            None,
            server.server_port,
        ):
            raise net_guard.BlockedURLError("not a fixture")
        if port is not None:
            connections.append(host)
        return ["127.0.0.1"]

    monkeypatch.setattr(net_guard, "resolve_checked", fixture_address)
    with sync_playwright() as playwright, ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        executable = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None
        if not Path(executable or playwright.chromium.executable_path).exists():
            if os.environ.get("TESSERAE_REQUIRE_BROWSER_TESTS") == "1":
                pytest.fail("Chromium required")
            pytest.skip("Chromium not installed")
        port = server.server_port
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            browser = playwright.chromium.launch(executable_path=executable)
            start = f"http://start.example:{port}/start"
            request = renderer.RenderRequest(url=start, is_composer=False, allow_local=False)
            with renderer._new_composer_page(browser, request) as page:
                page.goto(start)
                assert page.url == f"http://page.example:{port}/page"
            assert (f"asset.example:{port}", "/asset") in hits
            assert {"start.example", "page.example", "asset.example"} <= set(connections)
            feed = renderer.FetchRequest(url=f"http://page.example:{port}/feed", allow_local=False)
            assert renderer._fetch_one(browser, feed) == "ok"
            assert (f"page.example:{port}", "/feed") in hits
            local = renderer.RenderRequest(url=f"http://127.0.0.1:{port}/local", is_composer=False)
            # Exercise the connection policy independently of page interception.
            with renderer._browser_context(browser, request, {}) as context:
                page = context.new_page()
                with pytest.raises(PlaywrightError, match="net::ERR_"):
                    page.goto(local.url, timeout=5000)
            assert not any(path == "/local" for _, path in hits)
            with renderer._new_composer_page(browser, local) as page:
                assert page.goto(local.url).ok
            assert (f"127.0.0.1:{port}", "/local") in hits
            browser.close()
        finally:
            server.shutdown()
            thread.join()
