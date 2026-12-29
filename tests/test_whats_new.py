"""What's new: the pictured list raised once after an update.

Which entries are pending for which install, that closing the dialog records
it, that a new install is shown nothing, and that every entry's picture and
link exist.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from app import whats_new
from app.main import REPO_ROOT, create_app
from app.semver import parse_version

NEWEST = max(parse_version(e.version) or () for e in whats_new.ENTRIES)
NEWEST_VERSION = ".".join(str(n) for n in NEWEST)


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Flask:
    # The suite keeps the dialog closed (tests/conftest.py); here it is the subject.
    monkeypatch.setattr("app.whats_new.AUTOSHOW", True)
    a = create_app(
        testing=False,
        data_root=tmp_path,
        plugins_dir=REPO_ROOT / "plugins",
        renderers_dir=REPO_ROOT / "renderers",
    )
    a.config["TESTING"] = True
    a.config["APP_VERSION"] = NEWEST_VERSION
    return a


def _store(app: Flask) -> Any:
    return app.config["SETTINGS_STORE"]


def _existing_install(app: Flask) -> Any:
    """Signed in on an install that finished setup before this feature: it is
    onboarded and has never recorded a version as seen."""
    client = app.test_client()
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    _store(app).patch_section("app", {"onboarded": True})
    return client


# -- the entries --------------------------------------------------------


def test_every_entry_has_its_picture_and_a_real_link(app: Flask) -> None:
    keys = [e.key for e in whats_new.ENTRIES]
    assert len(keys) == len(set(keys))
    with app.test_request_context():
        from flask import url_for

        for e in whats_new.ENTRIES:
            assert parse_version(e.version) is not None, e.key
            assert (REPO_ROOT / "static" / "whats-new" / e.image).is_file(), e.image
            assert e.alt and e.where and e.body, e.key
            assert bool(e.endpoint) == bool(e.link), e.key
            if e.endpoint:
                assert url_for(e.endpoint)


def test_a_release_stays_short() -> None:
    """Five or six at most: the rest belongs in the changelog."""
    per_release: dict[str, int] = {}
    for e in whats_new.ENTRIES:
        per_release[e.version] = per_release.get(e.version, 0) + 1
    assert max(per_release.values()) <= 6


# -- what is pending ----------------------------------------------------


def test_pending_is_what_came_after_the_version_seen(app: Flask) -> None:
    store = _store(app)

    store.patch_section("app", {whats_new.SEEN_KEY: "0.1.0"})
    assert whats_new.pending(store, NEWEST_VERSION)
    # Nothing from a release the install is not on yet.
    assert whats_new.pending(store, "0.2.0") == []

    store.patch_section("app", {whats_new.SEEN_KEY: NEWEST_VERSION})
    assert whats_new.pending(store, NEWEST_VERSION) == []


def test_an_install_older_than_the_feature_gets_the_newest_release(app: Flask) -> None:
    got = whats_new.pending(_store(app), NEWEST_VERSION)

    assert got
    assert {parse_version(e.version) for e in got} == {NEWEST}


def test_upgrade_from_0580_shows_the_studio_cards(app: Flask) -> None:
    store = _store(app)
    store.patch_section("app", {whats_new.SEEN_KEY: "0.580.0"})
    entries = whats_new.pending(store, "0.581.0")
    assert [entry.key for entry in entries] == [
        "studio-room",
        "studio-snap",
        "studio-copy",
        "studio-fit",
        "studio-hold",
    ]


def test_upgrade_from_0581_shows_only_the_new_cards(app: Flask) -> None:
    store = _store(app)
    store.patch_section("app", {whats_new.SEEN_KEY: "0.581.0"})
    entries = whats_new.pending(store, "0.582.0")
    assert [entry.key for entry in entries] == [
        "widget-copy",
        "lineup-choice",
        "gtfs-saved",
        "gallery-pair",
    ]


def test_switched_off_and_odd_versions_show_nothing(app: Flask) -> None:
    store = _store(app)

    assert whats_new.pending(store, "0.516.0-rc1") == []
    store.patch_section("app", {whats_new.OFF_KEY: True})
    assert whats_new.pending(store, NEWEST_VERSION) == []


# -- the dialog ---------------------------------------------------------


def test_dialog_is_raised_once_and_closing_records_it(app: Flask) -> None:
    client = _existing_install(app)

    html = client.get("/settings/about").get_data(as_text=True)
    assert "data-whats-new" in html
    assert f"What's new in Tesserae {NEWEST_VERSION}" in html
    for entry in whats_new.ENTRIES:
        if entry.version == NEWEST_VERSION:
            assert f"whats-new/{entry.image}" in html
    assert "whats-new/trmnl-button.svg" not in html

    assert client.post("/whats-new/seen", data={"again": "1"}).status_code == 204
    assert _store(app).get_section("app")[whats_new.SEEN_KEY] == NEWEST_VERSION
    assert "data-whats-new" not in client.get("/settings/about").get_data(as_text=True)


def test_unticking_turns_it_off_and_settings_turns_it_back_on(app: Flask) -> None:
    client = _existing_install(app)

    client.post("/whats-new/seen", data={"again": "0"})
    assert _store(app).get_section("app")[whats_new.OFF_KEY] is True

    resp = client.post("/whats-new/setting", data={"show": "on"}, follow_redirects=False)
    assert resp.location.endswith("/settings/system#whats-new")
    assert _store(app).get_section("app")[whats_new.OFF_KEY] is False

    client.post("/whats-new/setting", data={})
    assert _store(app).get_section("app")[whats_new.OFF_KEY] is True


def test_the_form_closes_it_without_scripts(app: Flask) -> None:
    client = _existing_install(app)

    resp = client.post("/whats-new/seen", data={"next": "/settings/about"}, follow_redirects=False)

    assert resp.status_code == 302
    assert resp.location.endswith("/settings/about")
    # The box was not ticked, which a plain form says by leaving it out.
    assert _store(app).get_section("app")[whats_new.OFF_KEY] is True
    assert _store(app).get_section("app")[whats_new.SEEN_KEY] == NEWEST_VERSION


def test_it_can_be_opened_again_on_request(app: Flask) -> None:
    client = _existing_install(app)
    client.post("/whats-new/seen", data={"again": "0"})

    assert "data-whats-new" not in client.get("/settings/system").get_data(as_text=True)
    assert "data-whats-new" in client.get("/settings/system?whats-new=1").get_data(as_text=True)


def test_a_new_install_is_shown_nothing(app: Flask) -> None:
    client = app.test_client()
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})

    wizard = client.get("/onboarding/welcome").get_data(as_text=True)
    assert "data-whats-new" not in wizard
    assert _store(app).get_section("app")[whats_new.SEEN_KEY] == NEWEST_VERSION

    client.post("/onboarding/finish")
    assert "data-whats-new" not in client.get("/settings/about").get_data(as_text=True)


def test_the_sign_in_page_never_carries_it(app: Flask) -> None:
    client = _existing_install(app)
    client.post("/logout")

    html = client.get("/login").get_data(as_text=True)
    assert "data-whats-new" not in html


def test_the_last_page_is_the_community_and_ways_to_support(app: Flask) -> None:
    client = _existing_install(app)

    html = client.get("/settings/about").get_data(as_text=True)
    dialog = html[html.index("data-whats-new") :]

    assert "Join the Discord" in dialog
    assert "https://discord.gg/" in dialog
    assert "https://github.com/sponsors/dmellok" in dialog
    assert "https://ko-fi.com/dmellok" in dialog
    # It comes after every entry, and the count includes it.
    last = len(whats_new.pending(_store(app), NEWEST_VERSION))
    assert f'data-whats-new-panel="{last}"' in dialog
    assert f"1 of {last + 1}" in dialog


@pytest.mark.parametrize(
    ("count", "days", "expected"),
    [(1, 60, False), (2, 1, True), (1, 61, True), (4, 94, True)],
)
def test_survey_eligibility_is_local_and_once(
    app: Flask, monkeypatch: pytest.MonkeyPatch, count: int, days: int, expected: bool
) -> None:
    client = _existing_install(app)
    app.config["APP_VERSION"] = whats_new.SURVEY_VERSION
    _store(app).patch_section("app", {whats_new.SEEN_KEY: "0.582.0"})
    monkeypatch.setattr(
        "app.app_factory._collect_nav_devices",
        lambda app: [{"id": str(i), "name": "Desk"} for i in range(count)],
    )
    monkeypatch.setattr("app.sponsor_prompt.install_age_days", lambda value: days)
    html = client.get("/settings/about").get_data(as_text=True)
    assert "Design a dashboard with Tess" in html
    assert ("tell them about Tesserae" in html) == expected
    if expected:
        panel = html.split('id="whats-new-panel-community"', 1)[1].split("</article>", 1)[0]
        assert "What do you use Tesserae for" in panel
        assert f"{days} days" not in panel
        assert f"{count} displays" not in panel
        assert 'href="https://tesserae.ink/survey/"' in html
        assert "tesserae.ink/survey/?" not in html
    else:
        assert "tesserae.ink/survey/" not in html
    client.post("/whats-new/seen", data={"again": "1"})
    reopened = client.get("/settings/about?whats-new=1").get_data(as_text=True)
    assert "tesserae.ink/survey/" not in reopened
    assert "tell them about Tesserae" not in reopened


def test_survey_respects_sponsorship_dismissal(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    from app import sponsor_prompt

    client = _existing_install(app)
    app.config["APP_VERSION"] = whats_new.SURVEY_VERSION
    sponsor_prompt.dismiss(_store(app))
    monkeypatch.setattr("app.sponsor_prompt.install_age_days", lambda value: 120)
    html = client.get("/settings/about").get_data(as_text=True)
    dialog = html.split("data-whats-new", 1)[1].split("data-whats-new-form", 1)[0]
    assert "tesserae.ink/survey/" in dialog
    assert "github.com/sponsors/" not in dialog
    assert "ko-fi.com/" not in dialog
    assert "Join the Discord" in dialog
