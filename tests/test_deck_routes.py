"""Deck admin routes: create / update / toggle / delete + graph validation."""

from __future__ import annotations

import json
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from flask import Flask

from app.main import REPO_ROOT, create_app
from app.state.page_store import Cell, Page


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
    ps = a.config["PAGE_STORE"]
    ps.save(Page(id="overview", name="Overview"))
    ps.save(Page(id="calendar", name="Calendar"))
    return a


def _sign_in(client) -> None:
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})


GRAPH = json.dumps(
    [
        {"page_id": "overview", "links": [{"target_page_id": "calendar", "button": "right"}]},
        {"page_id": "calendar", "links": [{"target_page_id": "overview", "button": "left"}]},
    ]
)


def _decks(app: Flask) -> list:
    return app.config["DECK_STORE"].all()


def _state(html: str) -> dict:
    """The lineup editor's JSON island (``app.deck_routes._editor_state``)."""
    return json.loads(html.split('id="dxe-data">', 1)[1].split("</script>", 1)[0])


def test_editor_save_persists_timer_advance(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    client.post(
        "/decks/editor-save",
        data={
            "name": "Loop",
            "pages": "overview,calendar",
            "advance": "timer",
            "advance_interval_minutes": "15",
            "advance_anchor": "07:30",
            "dwell[overview]": "45",
            "home": "overview",
        },
        follow_redirects=True,
    )
    decks = _decks(app)
    assert len(decks) == 1
    d = decks[0]
    assert d.advance == "timer"
    assert d.advance_interval_minutes == 15 and d.advance_anchor == "07:30"
    assert d.page("overview").dwell_minutes == 45
    assert d.page("calendar").dwell_minutes is None


def test_editor_save_defaults_to_manual(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    client.post(
        "/decks/editor-save",
        data={"name": "Tap", "pages": "overview,calendar"},
        follow_redirects=True,
    )
    assert _decks(app)[0].advance == "manual"


def test_editor_save_persists_advanced_timing(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    client.post(
        "/decks/editor-save",
        data={
            "name": "Adv",
            "pages": "overview,calendar",
            "advance": "timer",
            "advance_days": ["0", "2", "4"],
            "advance_end_at": "22:00",
            "advance_mode": "priority",
            "advance_min_hold_minutes": "10",
            "advance_priority": "7",
            "advance_smart_sync": "on",
            "advance_smart_sync_lead_s": "20",
        },
        follow_redirects=True,
    )
    d = _decks(app)[0]
    assert d.advance_days_of_week == [0, 2, 4] and d.advance_end_at == "22:00"
    assert d.advance_mode == "priority" and d.advance_min_hold_minutes == 10
    assert d.advance_priority == 7 and d.advance_smart_sync is True
    assert d.advance_smart_sync_lead_s == 20


def test_create_deck(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    resp = client.post(
        "/decks/new",
        data={"name": "Kitchen", "refresh_interval_minutes": "10", "graph_json": GRAPH},
    )
    assert resp.status_code in (302, 200)
    decks = _decks(app)
    assert len(decks) == 1
    assert decks[0].name == "Kitchen"
    assert decks[0].refresh_interval_minutes == 10
    assert decks[0].page_ids == ["overview", "calendar"]


def test_index_renders_and_lists_deck(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    client.post("/decks/new", data={"name": "Kdeck", "graph_json": GRAPH})
    resp = client.get("/decks")
    assert resp.status_code == 200
    assert "Kdeck" in resp.get_data(as_text=True)


def test_invalid_graph_json_flashes_without_crash(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    resp = client.post(
        "/decks/new", data={"name": "Bad", "graph_json": "{not json"}, follow_redirects=True
    )
    assert resp.status_code == 200
    assert _decks(app) == []


def test_link_to_page_not_in_deck_rejected(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    bad = json.dumps(
        [{"page_id": "overview", "links": [{"target_page_id": "ghost", "button": "right"}]}]
    )
    client.post("/decks/new", data={"name": "Bad", "graph_json": bad}, follow_redirects=True)
    assert _decks(app) == []


def test_update_preserves_enabled_and_changes_name(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    client.post("/decks/new", data={"name": "K", "graph_json": GRAPH})
    did = _decks(app)[0].id
    client.post(f"/decks/{did}/toggle")  # disable
    assert app.config["DECK_STORE"].get(did).enabled is False
    client.post(f"/decks/{did}/update", data={"name": "Renamed", "graph_json": GRAPH})
    updated = app.config["DECK_STORE"].get(did)
    assert updated.name == "Renamed"
    assert updated.enabled is False  # toggle state preserved across an edit


def test_delete_deck(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    client.post("/decks/new", data={"name": "K", "graph_json": GRAPH})
    did = _decks(app)[0].id
    client.post(f"/decks/{did}/delete")
    assert app.config["DECK_STORE"].get(did) is None


def test_suggestions_render_from_page_links(app: Flask) -> None:
    ps = app.config["PAGE_STORE"]
    ps.save(
        Page(
            id="overview",
            name="Overview",
            cells=[Cell(id="c1", x=0, y=0, w=12, h=6, on_tap="page:calendar")],
        )
    )
    ps.save(
        Page(
            id="calendar",
            name="Calendar",
            cells=[Cell(id="c2", x=0, y=0, w=12, h=6, on_tap="page:overview")],
        )
    )
    client = app.test_client()
    _sign_in(client)
    body = client.get("/decks").get_data(as_text=True)
    # Suggestions render inside the setup wizard as its intro screen.
    assert 'data-wizard-view="suggest"' in body
    assert "Your dashboards already link up" in body
    # A pre-filled create form is rendered for the suggestion.
    assert "graph_json" in body and "wizard-suggestion" in body


def test_update_sets_per_page_refresh(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    client.post("/decks/new", data={"name": "K", "graph_json": GRAPH})
    did = _decks(app)[0].id
    client.post(
        f"/decks/{did}/update",
        data={
            "name": "K",
            "refresh_interval_minutes": "20",
            "page_refresh_overview": "5",
            "page_refresh_calendar": "",
        },
    )
    deck = app.config["DECK_STORE"].get(did)
    assert deck.refresh_interval_minutes == 20
    assert deck.page("overview").refresh_interval_minutes == 5
    assert deck.page("calendar").refresh_interval_minutes is None  # blank -> inherit


def test_update_preserves_graph(app: Flask) -> None:
    # The management update doesn't submit the graph; links must survive.
    client = app.test_client()
    _sign_in(client)
    client.post("/decks/new", data={"name": "K", "graph_json": GRAPH})
    did = _decks(app)[0].id
    client.post(f"/decks/{did}/update", data={"name": "Renamed"})
    deck = app.config["DECK_STORE"].get(did)
    assert deck.name == "Renamed"
    assert any(lnk.target_page_id == "calendar" for lnk in deck.page("overview").links)


def test_sync_rederives_graph_from_page_links(app: Flask) -> None:
    ps = app.config["PAGE_STORE"]
    ps.save(Page(id="ov", name="Ov", cells=[Cell(id="c", x=0, y=0, w=12, h=6, on_tap="page:cal")]))
    ps.save(Page(id="cal", name="Cal", cells=[Cell(id="c", x=0, y=0, w=12, h=6, on_tap="page:ov")]))
    client = app.test_client()
    _sign_in(client)
    graph = json.dumps([{"page_id": "ov", "links": []}, {"page_id": "cal", "links": []}])
    client.post("/decks/new", data={"name": "D", "graph_json": graph})
    did = _decks(app)[0].id
    assert app.config["DECK_STORE"].get(did).page("ov").links == []
    client.post(f"/decks/{did}/sync")
    deck = app.config["DECK_STORE"].get(did)
    assert any(lnk.target_page_id == "cal" for lnk in deck.page("ov").links)


def test_edit_graph_advanced_replaces_graph(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    client.post("/decks/new", data={"name": "K", "graph_json": GRAPH})
    did = _decks(app)[0].id
    new_graph = json.dumps(
        [
            {"page_id": "overview", "links": []},
            {"page_id": "weather", "links": [{"target_page_id": "overview", "button": "left"}]},
        ]
    )
    client.post(f"/decks/{did}/graph", data={"graph_json": new_graph})
    assert set(app.config["DECK_STORE"].get(did).page_ids) == {"overview", "weather"}


def test_push_warms_all_pages_and_sends_entry(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Push button: warm every page x device, push the entry page,
    seed the nav position. No Playwright: pusher methods are stubbed."""
    client = app.test_client()
    _sign_in(client)
    client.post(
        "/decks/new",
        data={"name": "Live", "graph_json": GRAPH, "device_ids": "panel_a", "entry_page_id": ""},
    )
    deck = _decks(app)[0]
    assert deck.device_ids == ["panel_a"]

    warmed: list = []
    pushed: list = []

    class _Push:
        @staticmethod
        def warm_deck_page(page_id, device_id):
            warmed.append((device_id, page_id))
            return page_id != "calendar"  # one page fails to warm

        @staticmethod
        def push(page_id, **kwargs):
            pushed.append((page_id, tuple(sorted(kwargs.get("device_ids") or ()))))
            from app.push import PushResult

            return PushResult(status="sent", page_id=page_id)

    monkeypatch.setitem(app.config, "PUSH_MANAGER", _Push())
    resp = client.post(f"/decks/{deck.id}/push", follow_redirects=False)
    assert resp.status_code == 302
    assert set(warmed) == {("panel_a", "overview"), ("panel_a", "calendar")}
    assert pushed == [("overview", ("panel_a",))]
    nav = app.config["DECK_NAV_STORE"].get("panel_a")
    assert nav is not None and nav["page_id"] == "overview" and nav["deck_id"] == deck.id


def test_push_draws_nothing_ahead_for_a_lineup_drawn_when_requested(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#642: sending a "When requested" lineup shows its first dashboard and
    warms none; each of the others is drawn when a press asks for it."""
    client = app.test_client()
    _sign_in(client)
    client.post(
        "/decks/new",
        data={"name": "Live", "graph_json": GRAPH, "device_ids": "panel_a", "entry_page_id": ""},
    )
    deck = _decks(app)[0]
    app.config["DECK_STORE"].upsert(
        deck.model_copy(update={"refresh_interval_minutes": 0, "render_on_request": True})
    )
    warmed: list = []
    pushed: list = []

    class _Push:
        @staticmethod
        def warm_deck_page(page_id, device_id):
            warmed.append(page_id)
            return True

        @staticmethod
        def push(page_id, **kwargs):
            pushed.append(page_id)
            from app.push import PushResult

            return PushResult(status="sent", page_id=page_id)

    monkeypatch.setitem(app.config, "PUSH_MANAGER", _Push())
    assert client.post(f"/decks/{deck.id}/push").status_code == 302
    assert (warmed, pushed) == ([], ["overview"])


def test_push_requires_bound_devices(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    client.post("/decks/new", data={"name": "Unbound", "graph_json": GRAPH, "device_ids": ""})
    deck = _decks(app)[0]
    resp = client.post(f"/decks/{deck.id}/push")
    assert resp.status_code == 302
    # No crash, deck untouched, nav empty.
    assert app.config["DECK_NAV_STORE"].get("panel_a") is None


# -- deck editor (dense rail + inspector) -----------------------------------


def test_editor_renders_blank_and_existing(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    blank = _state(client.get("/decks/new").get_data(as_text=True))
    assert blank["isNew"] and blank["steps"] == [] and blank["when"]["mode"] == "at"
    client.post(
        "/decks/new",
        data={"name": "Live", "graph_json": GRAPH, "device_ids": ""},
    )
    deck = _decks(app)[0]
    state = _state(client.get(f"/decks/{deck.id}/edit").get_data(as_text=True))
    assert not state["isNew"] and state["deckId"] == deck.id
    assert [s["id"] for s in state["steps"]] == ["overview", "calendar"]
    assert state["when"]["mode"] == "manual"


def test_new_lineup_prefills_dashboard_and_safe_return(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    target = "/pages/overview?new=1#lineup"
    response = client.get("/decks/new", query_string={"page_id": "overview", "return": target})
    state = _state(response.text)
    assert [s["id"] for s in state["steps"]] == ["overview"]
    assert state["returnTo"] == target
    assert state["urls"]["back"] == target
    assert f'href="{target}"' in response.text
    saved = client.post(
        "/decks/new/lineup",
        data={
            "name": "Overview loop",
            "intent": "manual",
            "page_ids": "overview",
            "return": target,
        },
    ).get_json()
    assert saved["ok"] is True
    assert saved["editor_url"] == target
    assert saved["url"] == target


def test_first_editor_save_returns_but_later_saves_stay_on_lineup(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    target = "/pages/overview#schedules"
    data = {"name": "Loop", "pages": "overview", "return": target, "respond": "json"}
    first = client.post("/decks/editor-save", data=data).get_json()
    assert first["ok"] is True and first["url"] == target
    deck = app.config["DECK_STORE"].get(first["id"])
    later = client.post("/decks/editor-save", data={**data, "deck_id": deck.id}).get_json()
    assert later["ok"] is True and later["url"] == f"/decks/{deck.id}/edit"


@pytest.mark.parametrize(
    "target",
    [
        "https://evil.example/",
        "//evil.example/",
        "/\\evil.example/",
        "/%2fevil.example/",
        "/%5cevil.example/",
        "/%0devil",
    ],
)
def test_new_lineup_rejects_unsafe_return_paths(app: Flask, target: str) -> None:
    client = app.test_client()
    _sign_in(client)
    state = _state(client.get("/decks/new", query_string={"return": target}).text)
    assert state["returnTo"] == ""
    assert state["urls"]["back"] == "/decks"
    saved = client.post(
        "/decks/new/lineup",
        data={"name": "Safe", "intent": "manual", "page_ids": "overview", "return": target},
    ).get_json()
    assert saved["editor_url"] == f"/decks/{saved['id']}/edit"
    assert saved["url"].startswith("/decks?")
    saved = client.post(
        "/decks/editor-save",
        data={"name": "Safe editor", "pages": "overview", "return": target, "respond": "json"},
    ).get_json()
    assert saved["url"] == f"/decks/{saved['id']}/edit"


def test_new_lineup_prefill_follows_existing_dashboard_picker_rules(app: Flask) -> None:
    from app.state.panel_store import CanvasLayout

    pages = app.config["PAGE_STORE"]
    pages.save(Page(id="canvas", name="Canvas", layout_kind="canvas", canvas=CanvasLayout()))
    pages.save(Page(id="archived", name="Archived", archived=True))
    client = app.test_client()
    _sign_in(client)
    assert [s["id"] for s in _state(client.get("/decks/new?page_id=canvas").text)["steps"]] == [
        "canvas"
    ]
    for pid in ("missing", "archived"):
        assert _state(client.get("/decks/new", query_string={"page_id": pid}).text)["steps"] == []
    client.post("/decks/new", data={"name": "Existing", "graph_json": GRAPH})
    deck = _decks(app)[0]
    state = _state(client.get(f"/decks/{deck.id}/edit?page_id=canvas&return=/pages/canvas").text)
    assert [s["id"] for s in state["steps"]] == ["overview", "calendar"]
    assert state["returnTo"] == ""


@pytest.mark.parametrize("is_new", [False, True])
def test_dashboard_new_lineup_link_carries_first_real_display_and_return(
    app: Flask, is_new: bool
) -> None:
    from app import device_service

    for name in ("first", "second"):
        device_service.create_instance(
            devices=app.config["DEVICE_REGISTRY"],
            renderers=app.config["RENDERER_REGISTRY"],
            data_root=app.config["DEVICE_DATA_ROOT"],
            instance_id=name,
            kind_id="esp32_client",
        )
    pages = app.config["PAGE_STORE"]
    page = pages.get("overview")
    pages.save(page.model_copy(update={"device_ids": ["missing", "second", "first"]}))
    client = app.test_client()
    _sign_in(client)
    for bound in (True, False):
        if not bound:
            pages.save(page.model_copy(update={"device_ids": []}))
        body = client.get("/pages/overview", query_string={"new": "1"} if is_new else {}).text
        links = [unescape(part.split('"', 1)[0]) for part in body.split('href="')[1:]]
        query = parse_qs(
            urlsplit(next(link for link in links if link.startswith("/decks/new?"))).query
        )
        assert query["page_id"] == ["overview"]
        assert query.get("display") == (["second"] if bound else None)
        assert query["return"] == [
            "/pages/overview?new=1#lineup" if is_new else "/pages/overview#schedules"
        ]


def test_editor_save_js_shape_creates_deck_with_home(app: Flask) -> None:
    """The JS path: ordered CSV in ``pages``, home radio, timeout range,
    per-page override, devices chips."""
    client = app.test_client()
    _sign_in(client)
    resp = client.post(
        "/decks/editor-save",
        data={
            "deck_id": "",
            "name": "Kitchen stack",
            "pages": "overview,calendar",
            "home": "calendar",
            "timeout": "15",
            "refresh_interval_minutes": "30",
            "override[calendar]": "5",
            "enabled": "on",
        },
    )
    assert resp.status_code == 302
    deck = _decks(app)[0]
    assert [p.page_id for p in deck.pages] == ["overview", "calendar"]
    assert deck.home_page_id == "calendar"
    assert deck.home_timeout_minutes == 15
    assert deck.resolved_entry_page_id == "calendar"  # entry defaults to home
    cal = next(p for p in deck.pages if p.page_id == "calendar")
    assert cal.refresh_interval_minutes == 5
    assert deck.enabled is True


def test_editor_save_nojs_fallback_membership_and_order(app: Flask) -> None:
    """Without JS: member checkboxes + order[<id>] numerics decide the
    flip order; ``pages`` is empty."""
    client = app.test_client()
    _sign_in(client)
    resp = client.post(
        "/decks/editor-save",
        data={
            "deck_id": "",
            "name": "Fallback",
            "pages": "",
            "member": ["overview", "calendar"],
            "order[calendar]": "1",
            "order[overview]": "2",
            "home": "calendar",
            "timeout": "0",
            "refresh_interval_minutes": "60",
            "enabled": "on",
        },
    )
    assert resp.status_code == 302
    deck = _decks(app)[0]
    assert [p.page_id for p in deck.pages] == ["calendar", "overview"]
    assert deck.home_timeout_minutes == 0


def test_editor_save_updates_existing_preserving_id(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    client.post(
        "/decks/editor-save",
        data={"deck_id": "", "name": "First", "pages": "overview,calendar", "enabled": "on"},
    )
    deck = _decks(app)[0]
    client.post(
        "/decks/editor-save",
        data={
            "deck_id": deck.id,
            "name": "Renamed",
            "pages": "calendar",  # drop a page
            "home": "calendar",
            "timeout": "30",
            "enabled": "on",
        },
    )
    fresh = app.config["DECK_STORE"].get(deck.id)
    assert fresh.name == "Renamed"
    assert [p.page_id for p in fresh.pages] == ["calendar"]
    assert fresh.home_timeout_minutes == 30


def test_editor_save_rejects_empty_page_set(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    resp = client.post(
        "/decks/editor-save",
        data={"deck_id": "", "name": "Empty", "pages": "", "enabled": "on"},
    )
    assert resp.status_code == 302
    assert _decks(app) == []


def test_editor_save_derives_links_from_page_actions(app: Flask) -> None:
    """Pages carrying page:<id> tap links get their graph derived on
    save, same as Sync from links."""
    client = app.test_client()
    _sign_in(client)
    ps = app.config["PAGE_STORE"]
    ps.save(Page(id="a", name="A", cells=[Cell(id="c", x=0, y=0, w=12, h=6, on_tap="page:b")]))
    ps.save(Page(id="b", name="B", cells=[Cell(id="c", x=0, y=0, w=12, h=6, on_tap="page:a")]))
    client.post(
        "/decks/editor-save",
        data={"deck_id": "", "name": "Linked", "pages": "a,b", "enabled": "on"},
    )
    deck = _decks(app)[0]
    a = next(p for p in deck.pages if p.page_id == "a")
    assert any(link.target_page_id == "b" for link in a.links)


# -- "both" advance: timer AND taps (issue report, 2026-08-07) -------------


def _save_both_deck(client, name: str = "Mixed") -> None:
    client.post(
        "/decks/editor-save",
        data={
            "name": name,
            "pages": "overview,calendar",
            "advance": "both",
            "advance_interval_minutes": "20",
            "home": "overview",
        },
        follow_redirects=True,
    )


def test_editor_save_persists_both_advance(app: Flask) -> None:
    """``both`` is a valid mode (auto-cycle AND accept taps) and must survive
    the editor round trip like ``timer`` does."""
    client = app.test_client()
    _sign_in(client)
    _save_both_deck(client)
    d = _decks(app)[0]
    assert d.advance == "both"
    assert d.advance_interval_minutes == 20


def test_management_update_keeps_the_advance_mode(app: Flask) -> None:
    """The management form carries no advance controls. It used to rebuild the
    deck from only its own fields, so saving a name change silently reset an
    auto-advancing deck to manual, which is both "it stopped moving" and the
    "By hand" label at once."""
    client = app.test_client()
    _sign_in(client)
    _save_both_deck(client)
    deck_id = _decks(app)[0].id

    client.post(
        f"/decks/{deck_id}/update",
        data={"name": "Renamed", "refresh_interval_minutes": "10"},
        follow_redirects=True,
    )
    d = _decks(app)[0]
    assert d.name == "Renamed"
    assert d.advance == "both"  # not reset to the model default
    assert d.advance_interval_minutes == 20


def test_graph_edit_keeps_the_advance_mode(app: Flask) -> None:
    """Same reset via the advanced graph form, whose docstring already claimed
    the management fields were kept."""
    client = app.test_client()
    _sign_in(client)
    _save_both_deck(client)
    deck_id = _decks(app)[0].id

    client.post(
        f"/decks/{deck_id}/graph",
        data={"graph_json": '[{"page_id": "overview"}, {"page_id": "calendar"}]'},
        follow_redirects=True,
    )
    d = _decks(app)[0]
    assert d.advance == "both"
    assert d.advance_interval_minutes == 20


def test_editor_save_keeps_a_non_cycle_trigger(app: Flask) -> None:
    """The deck editor only authors the cycle shape. Re-saving an interval or
    daily deck through it must not silently convert it to a cycle."""
    client = app.test_client()
    _sign_in(client)
    _save_both_deck(client)
    store = app.config["DECK_STORE"]
    deck = store.all()[0]
    store.upsert(deck.model_copy(update={"advance_trigger": "daily", "advance_fires_at": "08:00"}))

    client.post(
        "/decks/editor-save",
        data={
            "deck_id": deck.id,
            "name": "Mixed",
            "pages": "overview,calendar",
            "advance": "both",
            "advance_interval_minutes": "20",
        },
        follow_redirects=True,
    )
    # Guard the premise: the save must have updated that deck, not created a
    # second one, or the assertions below pass without testing anything.
    assert len(store.all()) == 1
    d = store.all()[0]
    assert d.id == deck.id
    assert d.advance_trigger == "daily"
    assert d.advance_fires_at == "08:00"


def _daily_deck(app: Flask, fires_at: str = "06:00"):
    client = app.test_client()
    _sign_in(client)
    _save_both_deck(client)
    store = app.config["DECK_STORE"]
    deck = store.all()[0]
    store.upsert(
        deck.model_copy(
            update={
                "advance": "timer",
                "advance_trigger": "daily",
                "advance_fires_at": fires_at,
                "advance_anchor": "09:00",
                "advance_end_at": "18:00",
            }
        )
    )
    return client, store, deck


def test_editor_of_a_daily_lineup_edits_its_fire_time(app: Flask) -> None:
    """A daily lineup runs on advance_fires_at. The editor shows that time as
    "At a time", and saving a new one stores it; the cycle's anchor and stop,
    which a daily lineup ignores, stay as they were. (The old form's
    ``advance_fires_at`` field still saves the same way.)"""
    client, store, deck = _daily_deck(app)
    state = _state(client.get(f"/decks/{deck.id}/edit").get_data(as_text=True))
    assert state["when"] == {
        "mode": "at",
        "start": "06:00",
        "end": "",
        "days": [0, 1, 2, 3, 4, 5, 6],
        "kind": "daily",
    }
    base = {"deck_id": deck.id, "name": "Mixed", "pages": "overview,calendar"}
    resp = client.post(
        "/decks/editor-save",
        data={**base, "when_changed": "1", "when_mode": "at", "when_start": "18:00"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    d = store.get(deck.id)
    assert (d.advance, d.advance_trigger, d.advance_fires_at) == ("timer", "daily", "18:00")
    assert (d.advance_anchor, d.advance_end_at) == ("09:00", "18:00")
    client.post("/decks/editor-save", data={**base, "advance_fires_at": "07:15"})
    assert store.get(deck.id).advance_fires_at == "07:15"


def test_editor_save_without_the_fire_time_keeps_it(app: Flask) -> None:
    client, store, deck = _daily_deck(app)
    client.post(
        "/decks/editor-save",
        data={
            "deck_id": deck.id,
            "name": "Mixed",
            "pages": "overview,calendar",
            "advance": "timer",
        },
        follow_redirects=True,
    )
    d = store.get(deck.id)
    assert d.advance_fires_at == "06:00"
    assert (d.advance_anchor, d.advance_end_at) == ("09:00", "18:00")


def test_editor_of_an_interval_lineup_edits_its_window(app: Flask) -> None:
    client, store, deck = _daily_deck(app)
    store.upsert(
        store.get(deck.id).model_copy(
            update={
                "advance_trigger": "interval",
                "advance_fires_at": None,
                "advance_window_start": "08:00",
                "advance_window_end": "20:00",
            }
        )
    )
    state = _state(client.get(f"/decks/{deck.id}/edit").get_data(as_text=True))
    assert state["when"]["mode"] == "between" and state["when"]["kind"] == "interval"
    assert (state["when"]["start"], state["when"]["end"]) == ("08:00", "20:00")
    client.post(
        "/decks/editor-save",
        data={
            "deck_id": deck.id,
            "name": "Mixed",
            "pages": "overview",  # one dashboard: it stays an interval
            "when_changed": "1",
            "when_mode": "between",
            "when_start": "09:30",
            "when_end": "24:00",
        },
        follow_redirects=True,
    )
    d = store.get(deck.id)
    assert d.advance_trigger == "interval"
    assert (d.advance_window_start, d.advance_window_end) == ("09:30", None)
    assert (d.advance_anchor, d.advance_end_at) == ("09:00", "18:00")


def test_editor_save_keeps_settings_the_form_leaves_out(app: Flask) -> None:
    """The editor posts only what applies to the lineup and its display, so a
    field it leaves out (keep ready, the lineup interval, the advance mode,
    smart sync on a display that never sleeps) keeps its stored value."""
    client = app.test_client()
    _sign_in(client)
    _save_both_deck(client)
    store = app.config["DECK_STORE"]
    deck = _decks(app)[0]
    store.upsert(
        deck.model_copy(
            update={
                "refresh_interval_minutes": 45,
                "advance_smart_sync": True,
                "advance_priority": 3,
            }
        )
    )
    client.post(
        "/decks/editor-save",
        data={"deck_id": deck.id, "name": "Mixed", "pages": "overview,calendar"},
    )
    d = store.get(deck.id)
    assert (d.advance, d.advance_interval_minutes, d.refresh_interval_minutes) == ("both", 20, 45)
    assert d.advance_smart_sync is True and d.advance_priority == 3


def test_auto_advancing_save_without_a_timeout_stores_zero(app: Flask) -> None:
    """The editor disables the return-home control for timer / both, so the
    field isn't submitted. The server must read that as "off" rather than
    carrying a stale timeout that would park the panel on home between
    advances."""
    client = app.test_client()
    _sign_in(client)
    client.post(
        "/decks/editor-save",
        data={
            "name": "Loop",
            "pages": "overview,calendar",
            "advance": "manual",
            "home": "overview",
            "timeout": "5",
        },
        follow_redirects=True,
    )
    deck_id = _decks(app)[0].id
    assert _decks(app)[0].home_timeout_minutes == 5

    # Switch to an auto-advancing mode; the disabled control sends nothing.
    client.post(
        "/decks/editor-save",
        data={
            "deck_id": deck_id,
            "name": "Loop",
            "pages": "overview,calendar",
            "advance": "both",
            "advance_interval_minutes": "20",
            "home": "overview",
        },
        follow_redirects=True,
    )
    d = _decks(app)[0]
    assert d.advance == "both"
    assert d.home_timeout_minutes == 0


def _deck_with_deleted_page(app: Flask) -> None:
    from app.state.deck_model import Deck, DeckPage

    app.config["DECK_STORE"].upsert(
        Deck(
            id="rot",
            name="Rotation",
            pages=[
                DeckPage(page_id="gone123", dwell_minutes=7),
                DeckPage(page_id="overview"),
            ],
            advance="timer",
            advance_interval_minutes=30,
        )
    )


def test_editor_lists_a_deleted_dashboard_as_a_flagged_removable_step(app: Flask) -> None:
    _deck_with_deleted_page(app)
    client = app.test_client()
    _sign_in(client)
    state = _state(client.get("/decks/rot/edit").get_data(as_text=True))
    # Position 1 of 2, as stored, with its own dwell, so an untouched save keeps it.
    assert [s["id"] for s in state["steps"]] == ["gone123", "overview"]
    assert state["steps"][0]["dwell"] == 7
    assert state["pages"]["gone123"]["missing"] is True
    assert state["pages"]["gone123"]["name"] == "Missing dashboard (deleted)"


def test_saving_the_editor_unchanged_keeps_a_deleted_step_and_remove_persists(
    app: Flask,
) -> None:
    _deck_with_deleted_page(app)
    client = app.test_client()
    _sign_in(client)
    keep = client.post(
        "/decks/editor-save",
        data={"deck_id": "rot", "name": "Rotation", "pages": "gone123,overview",
              "advance": "timer", "advance_interval_minutes": "30"},
        follow_redirects=True,
    )  # fmt: skip
    assert keep.status_code == 200
    deck = app.config["DECK_STORE"].get("rot")
    assert [p.page_id for p in deck.pages] == ["gone123", "overview"]
    assert deck.page("gone123").dwell_minutes == 7
    # The Remove button drops it from the posted order; that is what persists.
    client.post(
        "/decks/editor-save",
        data={"deck_id": "rot", "name": "Rotation", "pages": "overview",
              "advance": "timer", "advance_interval_minutes": "30"},
        follow_redirects=True,
    )  # fmt: skip
    assert [p.page_id for p in app.config["DECK_STORE"].get("rot").pages] == ["overview"]


def test_editor_tile_shows_the_lineups_display_its_own_picture(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dashboard on displays of different shapes has one shared preview at the
    largest panel's ratio (a landscape picture cropped into a portrait tile). The
    editor swaps in the lineup display's own picture and size, as Lineups does."""
    import app.deck_routes as routes
    from app.lineups_view import DisplayShot
    from app.state.page_store import Page as PageModel

    app.config["PAGE_STORE"].save(PageModel(id="photos", name="Photos"))
    shot = DisplayShot(
        thumb_url="/compose/thumbs/portrait.png", width=1200, height=1600, composition_digest="d"
    )
    seen: dict[str, Any] = {}

    def fake_shots(device: Any, w: int, h: int, pages: list[Any]) -> dict[str, Any]:
        seen.update(device=device.id, size=(w, h), pages={p.id for p in pages})
        return {"photos": shot}

    class Door:
        id = "door"

    registry = app.config["DEVICE_REGISTRY"]
    monkeypatch.setattr(registry, "get", lambda did: Door() if did == "door" else None)
    monkeypatch.setattr(routes, "_device_size", lambda d: (1200, 1600, "1200×1600"))
    monkeypatch.setattr(routes, "_display_shots", fake_shots)
    client = app.test_client()
    _sign_in(client)
    state = _state(
        client.get("/decks/new", query_string={"display": "door", "page_id": "photos"}).text
    )
    assert seen["device"] == "door" and seen["size"] == (1200, 1600)
    page = state["pages"]["photos"]
    assert (page["thumb"], page["w"], page["h"]) == ("/compose/thumbs/portrait.png", 1200, 1600)
    assert state["pages"]["overview"]["thumb"] != "/compose/thumbs/portrait.png"


def test_editor_tile_keeps_the_shared_preview_while_its_own_picture_renders(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The display's own picture has no URL while it is queued to render. The
    tile keeps the shared preview then, instead of going blank until a reload."""
    import app.deck_routes as routes
    from app.lineups_view import DisplayShot
    from app.state.page_store import Page as PageModel

    app.config["PAGE_STORE"].save(PageModel(id="photos", name="Photos"))
    queued = DisplayShot(thumb_url="", width=1200, height=1600, composition_digest="")

    class Door:
        id = "door"

    registry = app.config["DEVICE_REGISTRY"]
    monkeypatch.setattr(registry, "get", lambda did: Door() if did == "door" else None)
    monkeypatch.setattr(routes, "_device_size", lambda d: (1200, 1600, "1200×1600"))
    monkeypatch.setattr(routes, "_display_shots", lambda *a: {"photos": queued})
    client = app.test_client()
    _sign_in(client)
    plain = _state(client.get("/decks/new").text)["pages"]["photos"]
    page = _state(client.get("/decks/new", query_string={"display": "door"}).text)["pages"][
        "photos"
    ]
    assert page["thumb"] and page["thumb"] == plain["thumb"]
    assert (page["w"], page["h"]) == (plain["w"], plain["h"])


# -- duplicate -----------------------------------------------------------------


def _door_frame(app: Flask) -> Any:
    from app.state.conditions import ha_condition
    from app.state.deck_model import Deck, DeckPage

    deck = Deck(
        id="door_frame",
        name="Door Frame",
        enabled=True,
        device_ids=["frame-1", "frame-2"],
        pages=[
            DeckPage(page_id="overview", dwell_minutes=20),
            DeckPage(
                page_id="calendar",
                conditions=[ha_condition("binary_sensor.printing", "==", "on")],
            ),
        ],
        advance="timer",
        advance_interval_minutes=15,
        advance_anchor="07:30",
        advance_window_start="07:00",
        advance_window_end="21:00",
        advance_days_of_week=[0, 2, 4],
        advance_mode="priority",
    )
    app.config["DECK_STORE"].upsert(deck)
    return deck


def test_duplicate_copies_the_lineup_and_starts_disabled(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    original = _door_frame(app)
    resp = client.post("/decks/door_frame/duplicate")
    copies = [d for d in _decks(app) if d.id != "door_frame"]
    assert len(copies) == 1
    copy = copies[0]
    assert copy.name == "Door Frame copy"
    assert copy.enabled is False
    # Everything else is the same lineup: dashboards, conditions, timing, days, displays.
    keep = {"id", "name", "enabled"}
    assert copy.model_dump(exclude=keep) == original.model_dump(exclude=keep)
    assert copy.pages[1].conditions == original.pages[1].conditions
    # The original is untouched.
    assert app.config["DECK_STORE"].get("door_frame") == original
    # Back on the Lineups page with the copy opened and highlighted.
    assert resp.status_code == 302
    loc = urlsplit(resp.headers["Location"])
    assert loc.path == "/decks"
    assert parse_qs(loc.query) == {"hl": [copy.id]}


def test_duplicate_twice_numbers_the_copies(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    _door_frame(app)
    client.post("/decks/door_frame/duplicate")
    client.post("/decks/door_frame/duplicate")
    names = sorted(d.name for d in _decks(app))
    assert names == ["Door Frame", "Door Frame copy", "Door Frame copy 2"]
    assert len({d.id for d in _decks(app)}) == 3


def test_duplicate_of_a_long_name_keeps_its_suffix_within_the_limit(app: Flask) -> None:
    """The rename field and the editor hold a name to 80 characters: the copy
    trims the name it was made from, never its own " copy N"."""
    client = app.test_client()
    _sign_in(client)
    original = _door_frame(app)
    long = ("Door Frame " * 8)[:80]
    assert len(long) == 80
    app.config["DECK_STORE"].upsert(original.model_copy(update={"name": long}))
    client.post("/decks/door_frame/duplicate")
    client.post("/decks/door_frame/duplicate")
    names = {d.name for d in _decks(app) if d.id != "door_frame"}
    assert names == {long[:75] + " copy", long[:73] + " copy 2"}
    assert all(len(n) == 80 for n in names)
    assert len({d.id for d in _decks(app)}) == 3


def test_duplicate_unknown_lineup_changes_nothing(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    resp = client.post("/decks/ghost/duplicate")
    assert resp.status_code == 302
    assert _decks(app) == []


def test_duplicate_is_post_only(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    _door_frame(app)
    assert client.get("/decks/door_frame/duplicate").status_code == 405
    assert len(_decks(app)) == 1


@pytest.mark.parametrize(
    "headers",
    [
        {"Sec-Fetch-Site": "cross-site"},
        {"Origin": "http://evil.example"},
        {"Referer": "http://evil.example/attack"},
    ],
)
def test_duplicate_refuses_cross_origin_posts(app: Flask, headers: dict[str, str]) -> None:
    client = app.test_client()
    _sign_in(client)
    _door_frame(app)
    resp = client.post("/decks/door_frame/duplicate", headers=headers)
    assert resp.status_code == 403
    assert len(_decks(app)) == 1


def test_duplicate_needs_sign_in(app: Flask) -> None:
    from app import auth

    auth.install_gate(app, app.config["SETTINGS_STORE"])
    auth.set_password(app.config["SETTINGS_STORE"], "abcdefgh")
    _door_frame(app)
    resp = app.test_client().post("/decks/door_frame/duplicate")
    assert resp.status_code in (302, 401, 403)
    assert len(_decks(app)) == 1


def test_a_new_daily_lineup_on_a_sleeping_display_does_not_send_at_wake(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A daily send happens at its time and never waits for a wake, and the
    editor offers no switch for it, so the flag is not set out of sight
    (#625). A lineup that runs over a window still gets it."""
    import app.deck_routes as deck_routes

    monkeypatch.setattr(deck_routes, "_sleeps", lambda _device_id: True)
    client = app.test_client()
    _sign_in(client)
    daily = client.post(
        "/decks/new/lineup",
        data={"name": "Morning", "when": "at", "start": "08:00", "page_ids": "overview"},
    ).get_json()
    assert daily["ok"] is True, daily
    window = client.post(
        "/decks/new/lineup",
        data={
            "name": "Day",
            "when": "between",
            "start": "09:00",
            "end": "17:00",
            "page_ids": "overview",
        },
    ).get_json()
    assert window["ok"] is True, window
    by_name = {d.name: d for d in _decks(app)}
    assert by_name["Morning"].advance_trigger == "daily"
    assert by_name["Morning"].advance_smart_sync is False
    assert by_name["Day"].advance_trigger != "daily"
    assert by_name["Day"].advance_smart_sync is True
