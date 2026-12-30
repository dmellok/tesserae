"""Exercise the real popup, form parser, responsive grid, and keyboard close."""

import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright

from app.main import REPO_ROOT
from tests.test_query_preview import app as app
from tests.test_query_preview import sign_in


@pytest.fixture
def browser():
    with sync_playwright() as p:
        executable = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE", p.chromium.executable_path)
        if not Path(executable).exists():
            pytest.skip("Playwright Chromium not installed")
        b = p.chromium.launch(executable_path=executable)
        yield b
        b.close()


def preview_page(app, browser, width=1200):
    client = app.test_client()
    sign_in(client)
    fragment = client.post(
        "/pages/canvas/source-form",
        json={
            "key": "picture_search",
            "sid": "art",
            "options": {"query": "saved"},
            "cell_w": 1600,
            "cell_h": 900,
        },
    ).get_data(as_text=True)
    css = "\n".join(
        (REPO_ROOT / "static" / "style" / path).read_text()
        for path in ("base.css", "forms.css", "query-preview.css")
    )
    js = (REPO_ROOT / "static" / "query-preview.js").read_text()
    html = f'<!doctype html><html><head><meta name="viewport" content="width=device-width"><style>{css}</style></head><body class="admin"><form id="options">{fragment}</form><script>{js}</script></body></html>'
    page = browser.new_page(viewport={"width": width, "height": 900})
    page.route(
        "http://preview.test/", lambda route: route.fulfill(body=html, content_type="text/html")
    )
    posts = []

    def api(route):
        data = {key: values[-1] for key, values in parse_qs(route.request.post_data).items()}
        posts.append(data)
        response = client.post("/plugins/picture_search/query-preview", data=data)
        route.fulfill(
            body=response.get_data(), status=response.status_code, content_type="application/json"
        )

    page.route("http://preview.test/plugins/picture_search/query-preview", api)
    page.route(
        "https://example.com/**",
        lambda route: route.fulfill(
            content_type="image/svg+xml",
            body='<svg xmlns="http://www.w3.org/2000/svg" width="480" height="320"><rect width="480" height="320" fill="#47595b"/><circle cx="320" cy="95" r="48" fill="#e8b184"/><path d="m0 320 160-230 170 230z" fill="#9eac97"/></svg>',
        ),
    )
    page.goto("http://preview.test/")
    return page, posts


@pytest.mark.parametrize("width,columns", [(1200, 4), (390, 2)])
def test_preview_current_values_twenty_images_and_keyboard_close(
    app, browser, width, columns, tmp_path
):
    page, posts = preview_page(app, browser, width)
    page.fill('[name="opt_query"]', '<img src=x onerror="alert(1)">')
    page.get_by_role("button", name="Preview query").click()
    page.wait_for_function("document.querySelectorAll('.query-preview-item').length === 20")
    assert posts[0]["opt_query"] == '<img src=x onerror="alert(1)">'
    assert page.locator(".query-preview-status").inner_text() == "20 of 25 eligible images"
    assert (
        page.locator(".query-preview-badge").first.inner_text() == '<img src=x onerror="alert(1)">'
    )
    assert page.locator(".query-preview-badge img").count() == 0
    show_tags = page.get_by_role("switch", name="Show tags")
    assert show_tags.is_checked()
    show_tags.press("Space")
    assert not show_tags.is_checked()
    assert page.locator(".query-preview-badges:visible").count() == 0
    assert page.locator(".query-preview-item img:visible").count() == 20
    page.get_by_text("Show tags", exact=True).click()
    assert show_tags.is_checked()
    assert page.locator(".query-preview-badges:visible").count() == 20
    assert len(posts) == 1
    assert (
        page.locator(".query-preview-grid").evaluate(
            "el => getComputedStyle(el).gridTemplateColumns.split(' ').length"
        )
        == columns
    )
    assert page.locator("dialog").evaluate("el => el.scrollWidth <= el.clientWidth")
    assert page.locator("body").evaluate("el => el.scrollWidth <= innerWidth")
    page.screenshot(path=str(tmp_path / "query-preview.png"))
    page.keyboard.press("Escape")
    page.locator("dialog").wait_for(state="detached")
    assert page.locator("dialog").count() == 0
    assert page.get_by_role("button", name="Preview query").evaluate(
        "el => el === document.activeElement"
    )
    page.close()


def test_batch_rate_limit_keeps_loaded_images_and_uses_server_countdown(app, browser, monkeypatch):
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_search")
    images = [{"id": i, "url": f"https://example.com/{i}.jpg"} for i in range(1, 51)]
    monkeypatch.setattr(
        plugin.server_module,
        "query_preview",
        lambda *a, **k: {
            "images": images[:20],
            "batch_images": images,
            "total": 50,
            "batch": {
                "endpoint": "/plugins/picture_search/batch",
                "target": 50,
                "targets": [],
                "width": 1600,
                "height": 900,
                "job": {"status": "idle", "retry_after": 0},
            },
        },
    )
    page, _ = preview_page(app, browser)
    actions = []

    def limited(route):
        actions.append(route.request.post_data)
        route.fulfill(
            status=429,
            json={
                "error": "Please wait before loading another batch.",
                "batch": {"job": {"status": "idle", "retry_after": 120}},
            },
        )

    page.route("http://preview.test/plugins/picture_search/batch", limited)
    page.get_by_role("button", name="Preview query").click()
    expect(page.locator(".query-preview-item")).to_have_count(50)
    button = page.get_by_role("button", name="Load new batch", exact=True)
    button.click()
    expect(button).to_be_disabled()
    expect(page.locator(".query-preview-notice")).to_contain_text("Please wait")
    expect(page.locator(".query-preview-cooldown")).to_contain_text("Reload available in")
    expect(page.locator(".query-preview-item")).to_have_count(50)
    assert len(actions) == 1
    page.close()


def test_empty_and_failed_previews_can_retry(app, browser, monkeypatch):
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_search")
    monkeypatch.setattr(
        plugin.server_module,
        "query_preview",
        lambda *a, **k: {"images": [], "error": "No matching artwork"},
    )
    page, posts = preview_page(app, browser)
    page.get_by_role("button", name="Preview query").click()
    page.get_by_text("No matching artwork", exact=True).wait_for()
    assert page.locator(".query-preview-item").count() == 0
    monkeypatch.setattr(
        plugin.server_module, "query_preview", lambda *a, **k: {"images": [], "total": 0}
    )
    page.get_by_role("button", name="Try again").click()
    page.get_by_text(
        "Try fewer filters, a different search, or allowing smaller images.", exact=True
    ).wait_for()
    assert len(posts) == 2
    page.get_by_role("button", name="Close query preview").click()
    page.locator("dialog").wait_for(state="detached")
    assert page.locator("dialog").count() == 0
    page.close()


def test_real_canvas_drawer_opens_preview_from_unsaved_options(app, browser, tmp_path):
    client = app.test_client()
    sign_in(client)
    location = client.post("/pages/canvas/new").location
    cid = location.rsplit("/", 1)[-1]
    response = client.post(
        f"/pages/canvas/c/{cid}/save",
        json={
            "els": [
                {
                    "id": "art",
                    "kind": "widget",
                    "widget": "picture_search",
                    "x": 0,
                    "y": 0,
                    "w": 900,
                    "h": 600,
                    "options": {"query": "saved"},
                }
            ]
        },
    )
    assert response.status_code == 200
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    page.set_default_timeout(5000)
    posts = []

    def serve(route):
        request = route.request
        parsed = urlsplit(request.url)
        path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        if parsed.path.endswith("/stream"):
            route.fulfill(body="", content_type="text/event-stream")
            return
        if parsed.path.endswith("/query-preview"):
            posts.append(parse_qs(request.post_data))
        with client.open(
            path,
            method=request.method,
            data=request.post_data_buffer,
            content_type=request.headers.get("content-type"),
        ) as response:
            route.fulfill(
                status=response.status_code,
                body=response.get_data(),
                headers={"Content-Type": response.content_type},
            )

    page.route("http://preview.test/**", serve)
    page.route("https://example.com/**", lambda route: route.fulfill(status=404))
    page.goto(f"http://preview.test{location}")
    page.locator('#panels-artboard [data-id="art"]').click()
    page.get_by_role("button", name="Configure").click()
    page.fill('[name="opt_query"]', "unsaved city")
    page.get_by_role("button", name="Preview query", exact=True).click()
    page.wait_for_function("document.querySelectorAll('.query-preview-item').length === 20")
    assert posts[0]["opt_query"] == ["unsaved city"]
    assert posts[0]["cell_w"] == ["900"]
    assert page.locator("dialog.query-preview").is_visible()
    assert page.locator("dialog.query-preview").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.screenshot(path=str(tmp_path / "canvas-query-preview.png"))
    page.keyboard.press("Escape")
    page.locator("dialog.query-preview").wait_for(state="detached")
    assert page.locator('[name="opt_query"]').input_value() == "unsaved city"
    page.close()


@pytest.mark.parametrize("width", [1200, 390])
def test_loaded_batch_shows_fifty_frame_selection_progress_and_cooldown(
    app, browser, monkeypatch, width, tmp_path
):
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_search")

    def payload(status="idle", found=0, retry=0, frame="tv", new=False):
        images = [
            {
                "id": i,
                "url": f"https://example.com/{i}.jpg",
                "width": 2400,
                "height": 1600,
                "permalink": f"https://example.com/images/{i}",
                "matches": ["Tag: landscape"],
            }
            for i in range(101 if new else 1, 151 if new else 51)
        ]
        return {
            "images": images[:20],
            "batch_images": images,
            "total": 50,
            "batch": {
                "endpoint": "/plugins/picture_search/batch",
                "target": 50,
                "frame_id": frame,
                "width": 1080 if frame == "lounge" else 3840,
                "height": 1920 if frame == "lounge" else 2160,
                "targets": [
                    {"id": "tv", "name": "Office Frame", "width": 3840, "height": 2160},
                    {"id": "lounge", "name": "Lounge Frame", "width": 1080, "height": 1920},
                ],
                "job": {
                    "status": status,
                    "found": found,
                    "pages": 2,
                    "requests": 2,
                    "retry_after": retry,
                    "target": 50,
                },
            },
        }

    monkeypatch.setattr(plugin.server_module, "query_preview", lambda *a, **k: payload())
    page, _posts = preview_page(app, browser, width)
    actions = []
    status_calls = [0]

    def batch_api(route):
        data = {k: v[-1] for k, v in parse_qs(route.request.post_data).items()}
        actions.append(data)
        action = data.get("action")
        frame = data.get("frame_id", "tv")
        if action == "start":
            response = payload("loading", 12, 300, frame)
        elif action == "status":
            status_calls[0] += 1
            response = (
                payload("loading", 35, 299, frame)
                if status_calls[0] == 1
                else payload("complete", 50, 298, frame, True)
            )
        else:
            response = payload(frame=frame)
        route.fulfill(json=response)

    page.route("http://preview.test/plugins/picture_search/batch", batch_api)
    page.get_by_role("button", name="Preview query").click()
    expect(page.locator(".query-preview-item")).to_have_count(50, timeout=1500)
    expect(page.get_by_role("combobox", name="Frame", exact=True)).to_be_visible()
    page.get_by_role("combobox", name="Frame", exact=True).select_option("lounge")
    expect(page.locator(".query-preview-context")).to_contain_text("1080 x 1920")
    button = page.get_by_role("button", name="Load new batch", exact=True)
    button.click()
    expect(page.get_by_role("progressbar", name="New batch progress")).to_have_attribute(
        "value", "12"
    )
    expect(page.locator(".query-preview-item")).to_have_count(50)
    expect(page.get_by_role("button", name="Loading batch...", exact=True)).to_be_disabled()
    expect(page.locator(".query-preview-item a").first).to_have_attribute(
        "href", "https://example.com/images/101", timeout=6000
    )
    expect(button).to_be_disabled()
    expect(page.locator(".query-preview-cooldown")).to_contain_text("Reload available in")
    assert sum(row.get("action") == "start" for row in actions) == 1
    assert actions[0]["frame_id"] == "lounge"
    assert page.locator("dialog").evaluate("el=>el.scrollWidth<=el.clientWidth")
    page.screenshot(path=str(tmp_path / f"loaded-batch-{width}.png"))
    count = len(actions)
    page.keyboard.press("Escape")
    page.wait_for_timeout(1300)
    assert len(actions) == count
    page.close()
