"""Composer route shape, markup well-formedness."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from flask import Flask
from flask.testing import FlaskClient

from app import composer


def test_test_render_route_returns_cell_markup(client: FlaskClient) -> None:
    resp = client.get("/_test/render?plugin=clock&size=md")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'data-plugin="clock"' in body
    assert 'class="cell' in body


def test_font_face_datauri_embeds_woff2(client: FlaskClient) -> None:
    # Self-contained @font-face CSS (woff2 as data: URL) so the code element
    # sandbox can use a bundled font by name.
    resp = client.get("/fonts/face/fira_code.css")
    assert resp.status_code == 200
    assert resp.mimetype == "text/css"
    body = resp.get_data(as_text=True)
    assert "@font-face" in body
    assert "font-family: 'Fira Code'" in body
    assert "src: url(data:font/woff2;base64," in body


def test_font_face_datauri_unknown_404s(client: FlaskClient) -> None:
    assert client.get("/fonts/face/not_a_font.css").status_code == 404


def test_overlay_atlas_route_accepts_full_touch_charset(client: FlaskClient) -> None:
    # The touch-v3 atlas charset is 96 glyphs; the route's length cap must be
    # comfortably above it, or every touch atlas build 400s and the frame spec
    # ships without text labels.
    from app.touch_atlas import TOUCH_CHARSET

    resp = client.get(
        "/compose/_overlay_atlas",
        query_string={"px": 28, "weight": 700, "chars": TOUCH_CHARSET},
    )
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'id="strip"' in body or "id='strip'" in body
    # Every requested glyph made it into the strip.
    assert body.count("<span") == len(TOUCH_CHARSET)
    # The renderer waits for this flag; without it each atlas build sits out
    # the 25 s compose timeout before it captures.
    assert "window.__tesseraeComposed = true" in body


def test_test_render_unknown_plugin_still_routes(client: FlaskClient) -> None:
    # /_test/render mounts whatever plugin id you give it; the client-side
    # composer surfaces the load failure rather than the server refusing.
    resp = client.get("/_test/render?plugin=does_not_exist&size=md")
    assert resp.status_code == 200
    assert 'data-plugin="does_not_exist"' in resp.get_data(as_text=True)


def test_test_render_rejects_bad_size(client: FlaskClient) -> None:
    resp = client.get("/_test/render?plugin=clock&size=enormous")
    assert resp.status_code == 400


def test_test_render_honours_fragment(client: FlaskClient) -> None:
    """?fragment=<id> renders a single declared fragment (data-fragment flows to
    the widget's ctx.cell.fragment); an unknown fragment 400s."""
    resp = client.get("/_test/render?plugin=weather_now&size=md&fragment=temp")
    assert resp.status_code == 200
    assert 'data-fragment="temp"' in resp.get_data(as_text=True)
    # Default (no fragment) renders the whole widget.
    full = client.get("/_test/render?plugin=weather_now&size=md")
    assert 'data-fragment="full"' in full.get_data(as_text=True)
    # Unknown fragment id is rejected.
    assert client.get("/_test/render?plugin=weather_now&size=md&fragment=nope").status_code == 400


def test_test_render_honours_explicit_wh(client: FlaskClient) -> None:
    """Explicit ?w&h override the size preset for the cell + panel dims
    (Screenshot Contract); out-of-range values clamp rather than 400 or
    overflow the viewport."""
    html = client.get("/_test/render?plugin=clock&w=300&h=200").get_data(as_text=True)
    assert 'data-cell-w="300"' in html
    assert 'data-panel-w="300"' in html
    # Above/below the bounds clamp to 4096 / 16.
    clamped = client.get("/_test/render?plugin=clock&w=999999&h=1").get_data(as_text=True)
    assert 'data-cell-w="4096"' in clamped


def test_compose_route_404s_on_unknown_page(client: FlaskClient) -> None:
    resp = client.get("/compose/nonexistent")
    assert resp.status_code == 404


# -- cached hover-preview PNG (dashboards list) ---------------------------


def _tiny_png() -> bytes:
    from io import BytesIO

    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (8, 8), "white").save(buf, format="PNG")
    return buf.getvalue()


def test_page_preview_token_stable_and_changes() -> None:
    """The token is stable for an unchanged page + dims, changes when a
    render-affecting field changes, and ignores volatile concurrency
    metadata (a no-op save shouldn't bust the cache)."""
    from app.state.page_store import Page

    p = Page(id="p1", name="Weather", layout_kind="grid", theme="light")
    t = composer.page_preview_token(p, (400, 300))
    assert t == composer.page_preview_token(p, (400, 300))  # stable
    # Different resolved dims -> different token (a rebinding changes the look).
    assert composer.page_preview_token(p, (800, 600)) != t
    # A content change (theme) rotates it.
    assert composer.page_preview_token(p.model_copy(update={"theme": "dark"}), (400, 300)) != t
    # updated_at / updated_by are excluded, so they don't rotate it.
    same = p.model_copy(update={"updated_at": "2026-07-17T00:00:00Z", "updated_by": "ui"})
    assert composer.page_preview_token(same, (400, 300)) == t


def test_compose_preview_first_hit_enqueues_then_serves_cache(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first hit doesn't render inline: it returns 202 (client falls back
    to the iframe) and enqueues a background render. Once that lands, the same
    URL serves the cached PNG without re-rendering."""
    from app import preview_cache
    from app.state.page_store import Page

    app.config["PAGE_STORE"].save(Page(id="pg", name="Grid", layout_kind="grid"))
    calls: list[int] = []
    png = _tiny_png()
    monkeypatch.setattr("app.renderer.render_to_png", lambda req, pool=None: calls.append(1) or png)
    client = app.test_client()

    first = client.get("/compose/pg/preview.png")
    assert first.status_code == 202  # not ready; enqueued a background render
    assert first.headers.get("Cache-Control") == "no-store"

    preview_cache.join()  # block until the background worker finishes
    cache_dir = app.config["DATA_ROOT"] / "core" / "previews"
    assert list(cache_dir.glob("pg__*.png"))
    assert len(calls) == 1

    second = client.get("/compose/pg/preview.png")
    assert second.status_code == 200 and second.mimetype == "image/png"
    assert second.get_data() == png
    assert len(calls) == 1  # served from cache, not re-rendered


def test_compose_preview_re_renders_after_edit(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    """Editing the dashboard rotates the token, so the next request enqueues a
    fresh render and prunes the stale image."""
    from app import preview_cache
    from app.state.page_store import Page

    store = app.config["PAGE_STORE"]
    store.save(Page(id="pg", name="Grid", layout_kind="grid", theme="light"))
    calls: list[int] = []
    monkeypatch.setattr(
        "app.renderer.render_to_png", lambda req, pool=None: calls.append(1) or _tiny_png()
    )
    client = app.test_client()
    client.get("/compose/pg/preview.png")
    preview_cache.join()
    assert len(calls) == 1

    store.save(Page(id="pg", name="Grid", layout_kind="grid", theme="dark"))  # edit
    client.get("/compose/pg/preview.png")
    preview_cache.join()
    assert len(calls) == 2  # re-rendered for the new content
    # Only the current version's file remains (stale one pruned).
    cache_dir = app.config["DATA_ROOT"] / "core" / "previews"
    assert len(list(cache_dir.glob("pg__*.png"))) == 1


def test_compose_preview_renders_in_the_configured_timezone(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The preview render must carry the configured zone like a push does.

    ``preview_cache`` renders on a daemon thread with no app context, so the
    zone has to be resolved on the request thread and threaded through. Left
    unset, Chromium uses the container clock (UTC under Docker) and a clock
    widget in the thumbnail disagrees with the frame the panel was sent."""
    from app import preview_cache
    from app.state.page_store import Page

    app.config["PAGE_STORE"].save(Page(id="pg_tz", name="Grid", layout_kind="grid"))
    app.config["SETTINGS_STORE"].patch_section("app", {"timezone": "Australia/Melbourne"})
    seen: list[Any] = []
    monkeypatch.setattr(
        "app.renderer.render_to_png", lambda req, pool=None: seen.append(req) or _tiny_png()
    )

    app.test_client().get("/compose/pg_tz/preview.png")
    preview_cache.join()

    assert len(seen) == 1
    assert seen[0].timezone_id == "Australia/Melbourne"


def _record_push(app: Flask, page_id: str, digest: str) -> None:
    """A successful push of ``page_id`` whose composition PNG is on disk."""
    renders = app.config["DATA_ROOT"] / "core" / "renders"
    renders.mkdir(parents=True, exist_ok=True)
    (renders / f"{digest}.png").write_bytes(_tiny_png())
    app.config["EVENT_LOG"].record(
        type="push",
        source="page",
        target=page_id,
        status="sent",
        digest=digest,
        extra={"composition_digest": digest},
    )


def test_compose_preview_sent_serves_the_pushed_frame(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``?sent=1`` answers "what is on that screen" with the frame the panel
    was actually given, not a re-render. A dashboard whose output moves on its
    own (a fractal) can never be reproduced by re-rendering, so the card would
    otherwise show something the panel has never displayed."""
    from app.state.page_store import Page

    app.config["PAGE_STORE"].save(Page(id="pg_sent", name="Grid", layout_kind="grid"))
    _record_push(app, "pg_sent", "abc123")
    calls: list[int] = []
    monkeypatch.setattr(
        "app.renderer.render_to_png", lambda req, pool=None: calls.append(1) or _tiny_png()
    )

    resp = app.test_client().get("/compose/pg_sent/preview.png?sent=1")
    try:
        assert resp.status_code == 200 and resp.mimetype == "image/png"
        assert resp.headers.get("ETag") == '"abc123"'
        assert resp.get_data()  # a real image, not an empty body
        assert calls == []  # served from the pushed composition, never re-rendered
    finally:
        resp.close()  # send_from_directory holds the file open until consumed


def test_compose_preview_sent_falls_back_when_never_pushed(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dashboard with no push history has no frame to show, so ``sent=1``
    falls through to the normal render path rather than 404ing the card."""
    from app import preview_cache
    from app.state.page_store import Page

    app.config["PAGE_STORE"].save(Page(id="pg_never", name="Grid", layout_kind="grid"))
    monkeypatch.setattr("app.renderer.render_to_png", lambda req, pool=None: _tiny_png())

    resp = app.test_client().get("/compose/pg_never/preview.png?sent=1")
    assert resp.status_code == 202  # enqueued a render, client falls back to the iframe
    preview_cache.join()  # drain, so the shared queue doesn't dedupe a later key


def test_compose_preview_without_sent_still_re_renders(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dashboards list keeps definition-based rendering, so edits show up
    while you work instead of being pinned to the last pushed frame."""
    from app import preview_cache
    from app.state.page_store import Page

    app.config["PAGE_STORE"].save(Page(id="pg_rerender", name="Grid", layout_kind="grid"))
    _record_push(app, "pg_rerender", "abc123")
    calls: list[int] = []
    monkeypatch.setattr(
        "app.renderer.render_to_png", lambda req, pool=None: calls.append(1) or _tiny_png()
    )

    assert app.test_client().get("/compose/pg_rerender/preview.png").status_code == 202
    preview_cache.join()
    assert calls == [1]


def test_compose_preview_unknown_page_404(client: FlaskClient) -> None:
    assert client.get("/compose/nope/preview.png").status_code == 404


def test_compose_preview_serves_existing_cache_without_render(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pre-existing cache file is served straight off disk, no render at all."""
    from app.state.page_store import Page

    page = Page(id="pg", name="Grid", layout_kind="grid")
    app.config["PAGE_STORE"].save(page)
    width, height = composer.preview_dims(
        page, app.config.get("DEVICE_REGISTRY"), app.config["SETTINGS_STORE"]
    )
    token = composer.page_preview_token(page, (width, height))
    cache_dir = app.config["DATA_ROOT"] / "core" / "previews"
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / f"pg__{token}.png").write_bytes(_tiny_png())

    def _boom(req: object, pool: object = None) -> bytes:
        raise AssertionError("should not render when cache exists")

    monkeypatch.setattr("app.renderer.render_to_png", _boom)
    resp = app.test_client().get("/compose/pg/preview.png")
    assert resp.status_code == 200 and resp.mimetype == "image/png"


def test_compose_preview_refresh_param_rerenders_stale(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """?refresh=<s> keeps live-status thumbnails honest: the token only tracks
    the page definition, so a clock's preview would otherwise freeze at first
    render. A cached image older than the window is served as-is but queued
    for a forced re-render, with revalidation caching instead of max-age."""
    import os

    from app import preview_cache
    from app.state.page_store import Page

    app.config["PAGE_STORE"].save(Page(id="pg", name="Grid", layout_kind="grid"))
    calls: list[int] = []
    monkeypatch.setattr(
        "app.renderer.render_to_png", lambda req, pool=None: calls.append(1) or _tiny_png()
    )
    client = app.test_client()
    client.get("/compose/pg/preview.png")
    preview_cache.join()
    assert len(calls) == 1

    # Fresh enough: served from cache, no re-render, but revalidation caching.
    resp = client.get("/compose/pg/preview.png?refresh=300")
    preview_cache.join()
    assert resp.status_code == 200
    assert resp.headers.get("Cache-Control") == "private, no-cache"
    assert len(calls) == 1

    # Age the cached file past the window: still served now, re-render queued.
    cache_dir = app.config["DATA_ROOT"] / "core" / "previews"
    cached = next(iter(cache_dir.glob("pg__*.png")))
    old = cached.stat().st_mtime - 3600
    os.utime(cached, (old, old))
    resp = client.get("/compose/pg/preview.png?refresh=300")
    preview_cache.join()
    assert resp.status_code == 200
    assert len(calls) == 2  # forced background re-render despite same token

    # Without the param the old immutable behaviour is unchanged.
    resp = client.get("/compose/pg/preview.png")
    assert resp.headers.get("Cache-Control") == "private, max-age=86400"


def test_canvas_page_renders_via_compose(app: Flask) -> None:
    """A dashboard with layout_kind='canvas' renders its freeform layout through
    the same /compose/<page_id> route grid pages use, so push / scheduler /
    rotation drive it by page id."""
    from app.state.page_store import Page
    from app.state.panel_store import CanvasLayout, Element

    store = app.config["PAGE_STORE"]
    store.save(
        Page(
            id="cvs1",
            name="Freeform",
            layout_kind="canvas",
            canvas=CanvasLayout(
                w=600,
                h=400,
                els=[
                    Element(id="e1", kind="text", text="HeyThere", x=10, y=10, w=120, h=40),
                    Element(id="e2", widget="clock", fragment="full", x=0, y=0, w=200, h=200),
                ],
            ),
        )
    )
    body = app.test_client().get("/compose/cvs1").get_data(as_text=True)
    assert "panels-stage" in body  # the scaled canvas stage
    assert 'data-plugin="clock"' in body  # widget element mounted
    assert 'class="deco"' in body and "HeyThere" in body  # decoration element present


def test_compose_fresh_flag_threads_to_canvas_fetch(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``/compose/<id>?fresh=1`` reaches every canvas widget fetch as
    ``fresh=True`` (skip last-good fallback, set ctx["fresh"]), so the MCP
    render_preview/render_report fresh flag really bypasses data caches."""
    from app.state.page_store import Page
    from app.state.panel_store import CanvasLayout, Element

    app.config["PAGE_STORE"].save(
        Page(
            id="cvsf",
            name="F",
            layout_kind="canvas",
            canvas=CanvasLayout(
                w=400,
                h=300,
                els=[
                    Element(
                        id="d1",
                        kind="data",
                        source="weather_now",
                        field="temp",
                        x=0,
                        y=0,
                        w=100,
                        h=50,
                    )
                ],
            ),
        )
    )
    seen: list[bool] = []
    real = composer._fetch_plugin_data

    def spy(*args: object, **kwargs: object) -> object:
        seen.append(bool(kwargs.get("fresh", False)))
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(composer, "_fetch_plugin_data", spy)
    client = app.test_client()
    assert client.get("/compose/cvsf").status_code == 200
    assert seen and all(f is False for f in seen)
    seen.clear()
    assert client.get("/compose/cvsf?fresh=1").status_code == 200
    assert seen and all(f is True for f in seen)


def test_canvas_data_and_html_render_via_compose(app: Flask) -> None:
    """A data primitive (bound to a widget field) and a custom-HTML element render
    through compose, and an element may sit partly off-canvas (negative x)."""
    from app.state.page_store import Page
    from app.state.panel_store import CanvasLayout, Element

    app.config["PAGE_STORE"].save(
        Page(
            id="cvs3",
            name="F",
            layout_kind="canvas",
            canvas=CanvasLayout(
                w=400,
                h=300,
                els=[
                    Element(
                        id="d1",
                        kind="data",
                        source="weather_now",
                        field="temp",
                        display="number",
                        x=-10,
                        y=5,
                        w=120,
                        h=60,
                    ),
                    Element(
                        id="h1",
                        kind="html",
                        html="<b>mini</b>",
                        css="b{color:red}",
                        x=200,
                        y=10,
                        w=120,
                        h=80,
                    ),
                ],
            ),
        )
    )
    body = app.test_client().get("/compose/cvs3").get_data(as_text=True)
    assert 'class="deco"' in body
    assert "weather_now" in body  # the data primitive's source is embedded
    assert "mini" in body  # the custom-HTML markup is embedded for the sandbox
    assert "left: -10px" in body  # negative x renders (partly off-canvas)


def test_canvas_render_loads_user_themes_and_bg_fallback(app: Flask) -> None:
    """The canvas render resolves user/community themes (parity with grid render)
    and falls back to the theme paper colour for an empty bg (not black), so the
    editor and the panel agree on the background."""
    from app.state.page_store import Page
    from app.state.panel_store import CanvasLayout

    app.config["PAGE_STORE"].save(
        Page(id="cbg", name="F", layout_kind="canvas", canvas=CanvasLayout(w=300, h=200, bg=""))
    )
    body = app.test_client().get("/compose/cbg").get_data(as_text=True)
    assert "user.css" in body and "community.css" in body  # user/community themes loaded
    assert "var(--bg, #F7F5F0)" in body  # empty bg → theme paper fallback, never black


def test_canvas_page_scales_to_target_panel(app: Flask) -> None:
    """An authored 300x200 canvas pushed to a 600x400 panel scales 2x."""
    from app.state.page_store import Page
    from app.state.panel_store import CanvasLayout

    store = app.config["PAGE_STORE"]
    store.save(Page(id="cvs2", name="F", layout_kind="canvas", canvas=CanvasLayout(w=300, h=200)))
    body = app.test_client().get("/compose/cvs2?w=600&h=400").get_data(as_text=True)
    assert "scale(2" in body  # min(600/300, 400/200) == 2.0


def test_canvas_page_roundtrips_in_page_store(tmp_path: object) -> None:
    """A canvas dashboard persists its layout_kind + canvas payload through the
    normal PageStore, so it's a first-class page (schedulable, bindable)."""
    from pathlib import Path

    from app.state.page_store import Page, PageStore
    from app.state.panel_store import CanvasLayout, Element

    path = Path(str(tmp_path)) / "pages.json"
    store = PageStore(path)
    store.save(
        Page(
            id="c1",
            name="Freeform",
            layout_kind="canvas",
            device_ids=["kitchen"],
            canvas=CanvasLayout(
                w=800,
                h=480,
                theme="dark",
                els=[Element(id="e", widget="clock", x=0, y=0, w=100, h=100)],
            ),
        )
    )
    reloaded = PageStore(path).get("c1")
    assert reloaded is not None
    assert reloaded.layout_kind == "canvas" and reloaded.device_ids == ["kitchen"]
    assert reloaded.canvas is not None
    assert reloaded.canvas.w == 800 and reloaded.canvas.theme == "dark"
    assert reloaded.canvas.els[0].widget == "clock"
    # A grid page keeps working unchanged (default layout_kind).
    grid = Page(id="g1", name="Grid")
    assert grid.layout_kind == "grid" and grid.canvas is None


def test_resolved_options_promotes_location_dict_to_coords_and_label(app: Flask) -> None:
    """The Settings → Server → Location fallback was removed in v0.64.14
    so weather widgets stop silently rendering "Melbourne weather" when
    the user hasn't picked anything. ``_resolved_options`` now promotes
    a ``location`` dict (from the search field) into the widget's
    ``latitude`` / ``longitude`` / ``label`` slots, and an empty cell
    returns missing-coords so widget code surfaces a friendly empty
    state instead of pretending."""
    with app.app_context():
        # Picked a city → coords + label flow through.
        out = composer._resolved_options(
            "weather_now",
            {
                "location": {
                    "name": "Berlin",
                    "latitude": 52.52,
                    "longitude": 13.405,
                },
            },
        )
        assert out["latitude"] == 52.52
        assert out["longitude"] == 13.405
        assert out["label"] == "Berlin"

        # Custom label overrides the city name from the location dict.
        out_custom = composer._resolved_options(
            "weather_now",
            {
                "location": {
                    "name": "Berlin",
                    "latitude": 52.52,
                    "longitude": 13.405,
                },
                "label": "Home",
            },
        )
        assert out_custom["label"] == "Home"
        assert out_custom["latitude"] == 52.52

        # Empty cell + no app-level location set → no coords, widget
        # code is expected to return an error / empty state from fetch().
        empty = composer._resolved_options("weather_now", {})
        assert empty.get("latitude") in (None, "")
        assert empty.get("longitude") in (None, "")


def test_resolved_options_falls_back_to_app_level_location_when_cell_empty(
    app: Flask,
) -> None:
    """v0.69.6 (issue #52 items 5 + 6): an empty cell inherits the
    Settings → Location picker so weather widgets Just Work after the
    user picks a global location, without having to pick again per cell.
    Same fallback catches the widget-type-swap case (swapping
    weather_now → weather_forecast on an existing cell): the new plugin
    sees the app-level location and doesn't force a re-search."""
    app.config["SETTINGS_STORE"].update_section(
        "app",
        {"location": {"name": "Berlin", "latitude": 52.52, "longitude": 13.405}},
    )
    with app.app_context():
        out = composer._resolved_options("weather_now", {})
        assert out["latitude"] == 52.52
        assert out["longitude"] == 13.405
        assert out["label"] == "Berlin"

        # A cell that HAS its own location still wins over the app-level
        # one (per-cell picks are the more specific signal).
        out_cell = composer._resolved_options(
            "weather_now",
            {"location": {"name": "Melbourne", "latitude": -37.8, "longitude": 144.9}},
        )
        assert out_cell["latitude"] == -37.8
        assert out_cell["label"] == "Melbourne"


def test_geocode_parses_lat_lon_literal_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """A ``"lat,lon"`` location resolves without touching the network, so a
    hand-authored / MCP-set element with literal coordinates Just Works. Bad
    or out-of-range strings fall through to the name search, which we stub to
    fail here so the assertion stays hermetic."""

    def _no_network(*a: object, **k: object) -> object:
        raise RuntimeError("no network in tests")

    monkeypatch.setattr(composer, "fetch_json", _no_network)
    composer._GEOCODE_CACHE.clear()
    out = composer._geocode("-37.65, 145.09")
    assert out is not None
    assert out["latitude"] == -37.65 and out["longitude"] == 145.09
    # A non-coordinate string and an out-of-range pair both fall to the name
    # search, which is stubbed to fail → None (never a live lookup).
    assert composer._geocode("not a place") is None
    assert composer._geocode("999,999") is None


def test_resolved_options_geocodes_bare_string_location(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue: weather widgets ignored a bare-string location and always fell
    back to the sample city. ``_resolved_options`` (the one resolver the
    preview AND the push share) now geocodes a bare string, so a source with
    ``location: "South Morang"`` resolves to that place's coords and echoes
    "South Morang" as the label, not "Melbourne"."""

    def _fake_geocode(query: str) -> dict[str, float | str] | None:
        if query.strip().lower() == "south morang":
            return {"latitude": -37.65, "longitude": 145.09, "name": "South Morang"}
        return None

    monkeypatch.setattr(composer, "_geocode", _fake_geocode)  # type: ignore[attr-defined]
    with app.app_context():
        out = composer._resolved_options("weather_now", {"location": "South Morang"})
        assert out["latitude"] == -37.65
        assert out["longitude"] == 145.09
        assert out["label"] == "South Morang"

        # An unresolvable string does NOT fall back to the app-level location
        # (that was the silent-Melbourne bug): coords stay unset and the label
        # carries the query so the widget errors for the intended place.
        app.config["SETTINGS_STORE"].update_section(
            "app",
            {"location": {"name": "Melbourne", "latitude": -37.8, "longitude": 144.9}},
        )
        miss = composer._resolved_options("weather_now", {"location": "Nowhereville"})
        assert miss.get("latitude") in (None, "")
        assert miss.get("longitude") in (None, "")
        assert miss["label"] == "Nowhereville"


def test_canvas_render_surfaces_error_for_unresolvable_location(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In the render_preview code path (``_build_canvas_els``), a data element
    whose configured location can't be resolved keeps the widget's error
    payload instead of silently swapping in the demo sample."""
    from app.state.panel_store import Element

    monkeypatch.setattr(composer, "_geocode", lambda q: None)  # type: ignore[attr-defined]
    monkeypatch.setattr(
        composer,
        "_fetch_plugin_data",
        lambda *a, **k: {"error": "Location has invalid coordinates."},  # type: ignore[attr-defined]
    )
    with app.app_context():
        out = composer._build_canvas_els(
            [
                Element(
                    id="d1",
                    kind="data",
                    source="weather_now",
                    field="temp",
                    options={"location": "Nowhereville"},
                    x=0,
                    y=0,
                    w=100,
                    h=60,
                )
            ],
            400,
            300,
        )
        assert out[0]["data"].get("error")  # real error, not the Melbourne sample
        assert out[0]["data"].get("label") != "Melbourne"


def test_build_canvas_els_shares_fetch_across_same_widget(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Several elements bound to the same widget + options fetch once, not
    once per element (canvas dashboards commonly bind temp / humidity / wind
    data primitives to one weather source)."""
    from app.state.panel_store import Element

    calls: list[str] = []

    def _counting_fetch(plugin_id: str, opts: object, *a: object, **k: object) -> dict[str, int]:
        calls.append(plugin_id)
        return {"temp": 19, "humidity": 62}

    monkeypatch.setattr(composer, "_fetch_plugin_data", _counting_fetch)  # type: ignore[attr-defined]
    with app.app_context():
        composer._build_canvas_els(
            [
                Element(
                    id="a", kind="data", source="weather_now", field="temp", x=0, y=0, w=80, h=40
                ),
                Element(
                    id="b",
                    kind="data",
                    source="weather_now",
                    field="humidity",
                    x=0,
                    y=50,
                    w=80,
                    h=40,
                ),
                Element(id="c", widget="weather_now", fragment="temp", x=100, y=0, w=120, h=120),
            ],
            400,
            300,
        )
    # weather_now with the same resolved options fetched exactly once.
    assert calls.count("weather_now") == 1


def test_compose_measure_route_serves_measure_page(client: FlaskClient) -> None:
    """The loopback measure page exposes window.__measure for the MCP text-measuring
    helper and is reachable under /compose/ (static rule wins over /compose/<id>)."""
    resp = client.get("/compose/_measure")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "__measure" in body and "__tesseraeComposed" in body


def test_build_canvas_els_tags_data_source(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each element carries a data_source (live | sample | error | static | none) so
    the render report can tell the agent whether it saw real data."""
    from app.state.panel_store import Element

    monkeypatch.setattr(composer, "_fetch_plugin_data", lambda *a, **k: {"error": "boom"})
    with app.app_context():
        out = composer._build_canvas_els(
            [
                Element(id="w", widget="weather_now", x=0, y=0, w=100, h=100),
                Element(
                    id="wl",
                    widget="weather_now",
                    options={"location": {"name": "X", "latitude": 1.0, "longitude": 2.0}},
                    x=0,
                    y=0,
                    w=100,
                    h=100,
                ),
                Element(id="r", kind="rect", x=0, y=0, w=10, h=10),
            ],
            400,
            300,
        )
    by_id = {e["id"]: e for e in out}
    assert by_id["w"]["data_source"] == "sample"  # no location → demo sample
    assert by_id["wl"]["data_source"] == "error"  # configured but failing → real error
    assert by_id["r"]["data_source"] == "static"  # decoration


def test_resolved_options_migrates_legacy_flat_lat_lon(app: Flask) -> None:
    """Pre-v0.69.6 installs stored the app-level default as separate
    ``latitude`` + ``longitude`` numbers. When ``settings.app.location``
    is empty but those legacy fields are set, the composer promotes
    them so weather widgets keep working through the upgrade without
    forcing the user to re-pick."""
    app.config["SETTINGS_STORE"].update_section("app", {"latitude": 52.52, "longitude": 13.405})
    with app.app_context():
        out = composer._resolved_options("weather_now", {})
        assert out["latitude"] == 52.52
        assert out["longitude"] == 13.405
        # Legacy fields have no ``name`` so no auto-label; ``label`` stays
        # unset and the cell can render "no label" cleanly.
        assert not out.get("label")


def test_compose_panel_preview_quantises_existing_composition(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Panel view (#45) serves a quantised+dithered PNG built from the cached
    composition, without a re-render, and caches the quantised result keyed by
    gamut + dither."""
    import io

    from PIL import Image

    from app.state.page_store import Page

    page = Page(id="pg", name="Grid", layout_kind="grid")
    app.config["PAGE_STORE"].save(page)
    width, height = composer.preview_dims(
        page, app.config.get("DEVICE_REGISTRY"), app.config["SETTINGS_STORE"]
    )
    token = composer.page_preview_token(page, (width, height))
    cache_dir = app.config["DATA_ROOT"] / "core" / "previews"
    cache_dir.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    Image.new("RGB", (24, 18), (123, 200, 60)).save(buf, "PNG")
    (cache_dir / f"pg~panel{width}x{height}__{token}.png").write_bytes(buf.getvalue())

    def _boom(req: object, pool: object = None) -> bytes:
        raise AssertionError("should not render when the composition is cached")

    monkeypatch.setattr("app.renderer.render_to_png", _boom)
    resp = app.test_client().get("/compose/pg/panel.png?dither=none")
    assert resp.status_code == 200 and resp.mimetype == "image/png"
    # A quantised cache file was written (keyed by gamut + dither).
    assert list(cache_dir.glob("pg~panel*__none.png"))
    out = Image.open(io.BytesIO(resp.data))
    assert out.size == (24, 18)


def test_compose_panel_preview_202_when_composition_missing(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no cached composition yet, Panel view enqueues the render and 202s,
    same fallback as preview.png."""
    from app.state.page_store import Page

    monkeypatch.setattr("app.preview_cache.submit", lambda **kw: None)
    app.config["PAGE_STORE"].save(Page(id="pg2", name="Grid", layout_kind="grid"))
    resp = app.test_client().get("/compose/pg2/panel.png")
    assert resp.status_code == 202


def test_compose_panel_preview_unknown_page_404(client: FlaskClient) -> None:
    assert client.get("/compose/nope/panel.png").status_code == 404


# -- secret cell options stay out of the DOM (#234) ----------------------


def _webpage_page(headers: str) -> Any:
    from app.state.page_store import Cell, Page

    return Page(
        id="secretpg",
        name="Secret",
        layout_kind="grid",
        cells=[
            Cell(
                id="c1",
                plugin="webpage",
                x=0,
                y=0,
                w=400,
                h=300,
                options={"url": "https://dash.internal.test/s", "headers": headers},
            )
        ],
    )


def test_secret_cell_options_are_not_emitted_into_the_composed_page(app: Flask) -> None:
    """``compose.html`` serialises cell options into ``data-options`` for
    client-side widgets. A bearer token has no business being there: the
    composed page is fetchable over loopback and gets read by render reports
    and diagnostics. The webpage widget's headers are attached by Chromium's
    request interceptor instead, so nothing client-side needs them (#234)."""
    app.config["PAGE_STORE"].save(_webpage_page('{"Authorization": "Bearer super-secret"}'))
    body = app.test_client().get("/compose/secretpg").get_data(as_text=True)
    assert body.count("data-options") >= 1  # the attribute is still emitted
    assert "super-secret" not in body
    assert "Authorization" not in body
    # The non-secret options still reach the widget.
    assert "dash.internal.test" in body


def test_non_secret_options_are_untouched_by_the_redaction(app: Flask) -> None:
    """The strip is keyed on the manifest's ``secret`` flag, so a widget that
    declares none is byte-for-byte unaffected."""
    from app.state.page_store import Cell, Page

    app.config["PAGE_STORE"].save(
        Page(
            id="clockpg",
            name="Clock",
            layout_kind="grid",
            cells=[Cell(id="c1", plugin="clock", x=0, y=0, w=200, h=200, options={})],
        )
    )
    resp = app.test_client().get("/compose/clockpg")
    assert resp.status_code == 200
    assert 'data-plugin="clock"' in resp.get_data(as_text=True)


def test_compose_panel_preview_renders_at_requested_size(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Panel view passes the preview group's w/h (#364): the render is at that
    native size, each size has its own cache file, and sizes are clamped."""
    from app.state.page_store import Page

    calls: list[dict] = []
    monkeypatch.setattr("app.preview_cache.submit", lambda **kw: calls.append(kw))
    app.config["PAGE_STORE"].save(Page(id="pg3", name="Grid", layout_kind="grid"))
    client = app.test_client()
    assert client.get("/compose/pg3/panel.png?w=1200&h=1600").status_code == 202
    assert client.get("/compose/pg3/panel.png?w=800&h=480").status_code == 202
    assert [(c["width"], c["height"]) for c in calls] == [(1200, 1600), (800, 480)]
    assert calls[0]["cache_path"] != calls[1]["cache_path"]
    assert all(c.get("thumb_max") is None for c in calls)  # native, never downscaled
    client.get("/compose/pg3/panel.png?w=99999&h=1")
    assert (calls[2]["width"], calls[2]["height"]) == (
        composer.SCREENSHOT_MAX_DIM,
        composer.SCREENSHOT_MIN_DIM,
    )


def test_preview_dims_is_native_and_thumbnail_is_downscaled(app: Flask, tmp_path: Path) -> None:
    """Thumbnails lay out at the panel's native size and are shrunk afterwards
    (#364), so widget fonts/icons match a push instead of looking 2x too big."""
    import io
    from unittest.mock import patch

    from PIL import Image

    from app import preview_cache
    from app.state.page_store import Page

    page = Page(id="pg4", name="Grid", layout_kind="grid")
    with patch(
        "app.composer.resolve_panel_for_page",
        return_value=type("P", (), {"w": 1200, "h": 1600})(),
    ):
        assert composer.preview_dims(page, None, None) == (1200, 1600)

    buf = io.BytesIO()
    Image.new("RGB", (1200, 1600), "white").save(buf, "PNG")
    seen: list[tuple[int, int]] = []

    def fake_render(req: object, pool: object = None) -> bytes:
        seen.append((req.viewport_w, req.viewport_h))  # type: ignore[attr-defined]
        return buf.getvalue()

    out = tmp_path / ("pg4__" + "a" * 16 + ".png")
    with patch("app.renderer.render_to_png", fake_render):
        preview_cache.PreviewRenderQueue()._render(
            "http://x", "pg4", 1200, 1600, out, None, None, composer.PREVIEW_MAX_DIM
        )
    assert seen == [(1200, 1600)]
    with Image.open(out) as im:
        assert im.size == (600, 800)


def test_preview_render_eviction_is_scoped(tmp_path: Path) -> None:
    """A render only evicts its own prefix's older files: not a page whose id
    shares a ``__`` stem, and not a sibling Panel-view size (those age out)."""
    import os
    import time
    from unittest.mock import patch

    from app import preview_cache

    t, t2 = "a" * 16, "b" * 16
    mine_old = tmp_path / f"pg__{t}.png"
    other_page = tmp_path / f"pg__x__{t}.png"  # id "pg__x" is a different page
    sibling = tmp_path / f"pg~panel800x480__{t}.png"
    ancient = tmp_path / f"pg~panel640x480__{t}.png"
    for f in (mine_old, other_page, sibling, ancient):
        f.write_bytes(b"x")
    old = time.time() - 3 * 24 * 3600
    os.utime(ancient, (old, old))
    with patch("app.renderer.render_to_png", return_value=b"png"):
        preview_cache.PreviewRenderQueue()._render(
            "http://x", "pg", 1200, 1600, tmp_path / f"pg~panel1200x1600__{t2}.png", None
        )
    assert other_page.exists() and sibling.exists() and mine_old.exists()
    assert not ancient.exists()


def test_refresh_hint_is_the_longest_wait_within_the_window() -> None:
    from app.composer import refresh_hint_s

    assert refresh_hint_s([]) == 0
    assert (
        refresh_hint_s(
            [{"data": {"live_refresh_s": 6}}, {"data": None}, {"data": {"live_refresh_s": "x"}}]
        )
        == 6
    )
    assert refresh_hint_s([{"data": {"live_refresh_s": 1}}]) == 2, "below the floor rounds up to it"
    assert (
        refresh_hint_s([{"data": {"live_refresh_s": 500}}, {"data": {"live_refresh_s": 30}}]) == 120
    )
    assert refresh_hint_s([{"data": {"live_refresh_s": 0}}, {"data": {}}]) == 0


def test_pending_hint_sums_the_widgets_pending_work() -> None:
    from app.composer import pending_hint

    assert (
        pending_hint(
            [
                {"data": {"live_pending": 3}},
                {"data": {"live_pending": "2"}},
                {"data": {}},
                {"data": None},
            ]
        )
        == 5
    )
    assert pending_hint([{"data": {"live_pending": -4}}, {"data": {"live_pending": "x"}}]) == 0


@pytest.mark.parametrize(
    "gamut",
    [
        "rgb24",
        "waveshare_e6",
        "inky_7colour",
        "bwry_4",
        "bwr_3",
        "bwy_3",
        "gray_4",
        "gray_8",
        "gray_16",
        "mono",
        "kaleido3",
    ],
)
@pytest.mark.parametrize("width", [120, 121])
def test_test_display_preview_uses_its_palette_at_any_custom_size(app, gamut, width):
    import io

    from PIL import Image

    from app.quantizer import palette_for_gamut
    from app.state.page_store import Page, Panel

    page = Page(id="typed", name="Typed", panel=Panel(w=width, h=100), test_display_gamut=gamut)
    app.config["PAGE_STORE"].save(page)
    token = composer.page_preview_token(page, (width, 100))
    cache = app.config["DATA_ROOT"] / "core" / "previews"
    cache.mkdir(parents=True, exist_ok=True)
    source = io.BytesIO()
    Image.new("RGB", (width, 100), (123, 170, 210)).save(source, "PNG")
    (cache / f"typed~panel{width}x100__{token}.png").write_bytes(source.getvalue())
    response = app.test_client().get(f"/compose/typed/panel.png?w={width}&h=100")
    assert response.status_code == 200
    with Image.open(io.BytesIO(response.data)) as image:
        assert image.size == (width, 100)
        if gamut not in ("rgb24", "kaleido3"):
            assert set(image.convert("RGB").getdata()) <= set(palette_for_gamut(gamut))
        if gamut == "rgb24":
            assert image.convert("RGB").getpixel((0, 0)) == (123, 170, 210)


def test_typed_test_display_inherits_real_renderer_picture_settings(app):
    import io

    from PIL import Image

    from app.state.page_store import Page, Panel

    page = Page(id="virtual", name="Virtual", panel=Panel(w=120, h=100), test_display_gamut="mono")
    app.config["PAGE_STORE"].save(page)
    token = composer.page_preview_token(page, (120, 100))
    cache = app.config["DATA_ROOT"] / "core" / "previews"
    cache.mkdir(parents=True, exist_ok=True)
    source = io.BytesIO()
    Image.new("RGB", (120, 100), (120, 120, 120)).save(source, "PNG")
    (cache / f"virtual~panel120x100__{token}.png").write_bytes(source.getvalue())
    settings = app.config["SETTINGS_STORE"]
    settings.patch_section("renderers", {"esp32_bw_bin": {"dither": "none"}})
    first = app.test_client().get("/compose/virtual/panel.png?w=120&h=100")
    settings.patch_section("renderers", {"esp32_bw_bin": {"dither": "atkinson"}})
    second = app.test_client().get("/compose/virtual/panel.png?w=120&h=100")
    assert first.headers["ETag"] != second.headers["ETag"]
    assert first.data != second.data


def test_second_device_preview_captures_its_own_widget_context(app, monkeypatch):
    from types import SimpleNamespace

    from app.state.page_store import Page

    devices = {
        did: SimpleNamespace(id=did, panel={"w": 32, "h": 24}, renderer_ids=["esp32_bin"])
        for did in ("desk", "hall")
    }
    app.config["DEVICE_REGISTRY"] = SimpleNamespace(get=devices.get, devices=devices)
    app.config["PAGE_STORE"].save(Page(id="multi", name="Multi", device_ids=["desk", "hall"]))
    submitted = []
    monkeypatch.setattr("app.preview_cache.submit", lambda **kw: submitted.append(kw))
    for did in devices:
        assert (
            app.test_client().get(f"/compose/multi/panel.png?w=32&h=24&device={did}").status_code
            == 202
        )
    # The queue appends this to "?w=..&h=..", so it has to open with "&":
    # without it the size was lost and the smaller display's preview was laid
    # out for the first display and clipped (#616).
    assert [job["query"] for job in submitted] == ["&device_id=desk", "&device_id=hall"]
    assert submitted[0]["cache_path"] != submitted[1]["cache_path"]


def test_preview_render_keeps_size_and_extra_query_apart(tmp_path, monkeypatch):
    """The compose address a queued preview loads carries the size and the
    caller's extra parameters as separate parameters, with or without the
    caller's leading "&"."""
    from urllib.parse import parse_qs, urlsplit

    from app import preview_cache

    urls = []

    def fake_render(req, pool=None):
        urls.append(req.url)
        return b"png"

    monkeypatch.setattr("app.renderer.render_to_png", fake_render)
    for query in ("&device_id=hall", "device_id=hall"):
        preview_cache.render_now(
            base_url="http://lan.test:8000",
            page_id="multi",
            width=320,
            height=240,
            cache_path=tmp_path / "out.png",
            pool=None,
            query=query,
        )
    assert len(urls) == 2
    for url in urls:
        assert parse_qs(urlsplit(url).query) == {
            "w": ["320"],
            "h": ["240"],
            "device_id": ["hall"],
        }


def _two_display_page(app, monkeypatch, page_id, hall_panel, hall_renderer):
    """A page bound to a colour ``desk`` and a second ``hall`` display, with a
    grey composition seeded at every cache path the route asks to render."""
    import io
    from types import SimpleNamespace

    from PIL import Image

    from app.state.page_store import Page

    devices = {
        "desk": SimpleNamespace(
            id="desk", panel={"w": 32, "h": 24, "gamut": "waveshare_e6"}, renderer_ids=["esp32_bin"]
        ),
        "hall": SimpleNamespace(id="hall", panel=hall_panel, renderer_ids=[hall_renderer]),
    }
    app.config["DEVICE_REGISTRY"] = SimpleNamespace(get=devices.get, devices=devices)
    app.config["PAGE_STORE"].save(Page(id=page_id, name=page_id, device_ids=["desk", "hall"]))

    def seed(**job):
        source = io.BytesIO()
        Image.new("RGB", (job["width"], job["height"]), (120, 120, 120)).save(source, "PNG")
        job["cache_path"].parent.mkdir(parents=True, exist_ok=True)
        job["cache_path"].write_bytes(source.getvalue())
        seeded.append(job)

    seeded: list[dict] = []
    monkeypatch.setattr("app.preview_cache.submit", seed)
    return seeded


def test_classic_group_preview_uses_the_display_with_that_palette(app, monkeypatch):
    """The classic editor names a group's palette and size. A mono group on a
    page whose first display is colour must come back in mono's two inks."""
    import io

    from PIL import Image

    _two_display_page(
        app, monkeypatch, "mixed", {"w": 296, "h": 128, "gamut": "mono"}, "esp32_bw_bin"
    )
    client = app.test_client()
    url = "/compose/mixed/panel.png?gamut=mono&dither=floyd-steinberg&w=296&h=128"
    assert client.get(url).status_code == 202
    response = client.get(url)
    assert response.status_code == 200
    with Image.open(io.BytesIO(response.data)) as image:
        assert image.size == (296, 128)
        assert set(image.convert("RGB").getdata()) <= {(0, 0, 0), (255, 255, 255)}


def test_same_size_displays_keep_each_others_cached_render(app, monkeypatch):
    from app.preview_cache import PreviewRenderQueue

    seeded = _two_display_page(
        app, monkeypatch, "twins", {"w": 32, "h": 24, "gamut": "waveshare_e6"}, "esp32_bin"
    )
    client = app.test_client()
    for did in ("desk", "hall"):
        url = f"/compose/twins/panel.png?w=32&h=24&device={did}"
        assert client.get(url).status_code == 202
        assert client.get(url).status_code == 200
    desk, hall = (job["cache_path"] for job in seeded)
    # Publishing either display's render evicts older versions of its own only.
    PreviewRenderQueue._evict_stale(desk)
    PreviewRenderQueue._evict_stale(hall)
    assert desk.exists() and hall.exists()
    assert len(seeded) == 2
    for did in ("desk", "hall"):
        assert client.get(f"/compose/twins/panel.png?w=32&h=24&device={did}").status_code == 200
    assert len(seeded) == 2


def test_panel_preview_that_cannot_be_drawn_is_not_a_server_error(app, monkeypatch):
    _two_display_page(
        app, monkeypatch, "broken", {"w": 32, "h": 24, "gamut": "waveshare_e6"}, "esp32_bin"
    )
    client = app.test_client()
    url = "/compose/broken/panel.png?w=32&h=24&device=desk"
    assert client.get(url).status_code == 202

    def fail(error):
        def render(*args, **kwargs):
            raise error

        return render

    monkeypatch.setattr(
        "app.panel_preview.render_panel_preview",
        fail(ValueError("Unsupported panel buffer size for preview")),
    )
    assert client.get(url).status_code == 422
    # The composition was evicted between the cache check and the read.
    monkeypatch.setattr("app.panel_preview.render_panel_preview", fail(FileNotFoundError()))
    assert client.get(url).status_code == 202
