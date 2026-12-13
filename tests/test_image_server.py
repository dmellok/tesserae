"""A self-hosted image server (stable-diffusion.cpp's sd-server, LocalAI and
the like) as its own image service, "Self-hosted": its address, size and
optional key under Settings › Generative AI, never the OpenAI key, nothing
charged, and OpenAI still there beside it. No network: every call is faked."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from app import fal, gemini_images, genai, image_server, kie_images, openai_images
from app.main import REPO_ROOT, create_app

JPEG = b"\xff\xd8\xff\xe0fake-jpeg"
REF = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\nref").decode()
SERVER = "http://192.168.1.20:1234/v1"
PICTURE = json.dumps({"data": [{"b64_json": base64.b64encode(JPEG).decode()}]}).encode()


@pytest.fixture(autouse=True)
def _no_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "FAL_KEY",
        "FAL_API_KEY",
        "KIE_API_KEY",
        "TESSERAE_IMAGE_SERVER_URL",
        "TESSERAE_IMAGE_SERVER_SIZE",
        "TESSERAE_IMAGE_SERVER_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    for module in (openai_images, gemini_images, image_server):
        monkeypatch.setattr(module, "_BOUND_STORE", None)
    monkeypatch.setattr(kie_images, "_BOUND_STORE", None)


class _Answer:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def __enter__(self) -> _Answer:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self.body


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every request the server module makes, with its headers and timeout."""
    calls: list[dict[str, Any]] = []

    def fake_urlopen(req: Any, timeout: float) -> _Answer:
        calls.append(
            {
                "url": req.full_url,
                "headers": {k.lower(): v for k, v in req.header_items()},
                "body": req.data or b"",
                "timeout": timeout,
            }
        )
        if req.full_url.endswith("/models"):
            return _Answer(b'{"data": [{"id": "sd-cpp-local"}]}')
        return _Answer(PICTURE)

    monkeypatch.setattr(image_server.urllib.request, "urlopen", fake_urlopen)
    return calls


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


@pytest.mark.parametrize(
    ("typed", "clean"),
    [
        ("", ""),
        ("  http://nas:1234/v1/ ", "http://nas:1234/v1"),
        ("192.168.1.20:1234/v1", "http://192.168.1.20:1234/v1"),
        ("https://img.example/v1", "https://img.example/v1"),
        ("HTTP://nas:1234/v1", "HTTP://nas:1234/v1"),
        ("file:///etc/passwd", ""),
        ("ftp://nas/v1", ""),
    ],
)
def test_an_address_is_cleaned(typed: str, clean: str) -> None:
    assert image_server.clean_url(typed) == clean


@pytest.mark.parametrize(
    ("aspect", "edge", "size"),
    [
        ("4:3", 800, "800x608"),
        ("3:4", 800, "608x800"),
        ("1:1", 1024, "1024x1024"),
        ("16:9", 1024, "1024x576"),
        ("nonsense", 800, "800x608"),
    ],
)
def test_sizes_keep_the_aspect_in_multiples_of_16(aspect: str, edge: int, size: str) -> None:
    assert image_server.size_for(aspect, edge) == size


def test_without_an_address_there_is_no_server() -> None:
    assert image_server.url() == "" and image_server.resolve_key() == ""
    assert fal.painting_key({}) == ""
    with pytest.raises(image_server.ImageServerError, match="no image server address"):
        image_server.generate(image_server.NO_KEY, "p")


def test_openai_base_url_is_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """Set for a proxy in front of the real OpenAI, it must not stop the costing."""
    monkeypatch.setenv("OPENAI_BASE_URL", SERVER)
    assert image_server.url() == "" and image_server.resolve_key() == ""


def test_the_environment_can_name_a_server(
    sent: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TESSERAE_IMAGE_SERVER_URL", SERVER + "/")
    monkeypatch.setenv("TESSERAE_IMAGE_SERVER_SIZE", "800")
    assert image_server.resolve_key() == image_server.NO_KEY
    image_server.generate(image_server.resolve_key(), "p", refs=[REF], aspect="4:3")
    (call,) = sent
    assert call["url"] == SERVER + "/images/edits"
    assert "authorization" not in call["headers"]
    assert b'name="size"\r\n\r\n800x608' in call["body"]
    assert call["timeout"] == image_server.TIMEOUT_S


def test_own_server_paints_everything_never_sees_the_openai_key_and_charges_nothing(
    app: Flask, sent: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = app.config["SETTINGS_STORE"]
    monkeypatch.setattr(fal, "_http_json", lambda *a, **k: pytest.fail("went to fal.ai"))
    monkeypatch.setattr(openai_images, "_post", lambda *a, **k: pytest.fail("went to OpenAI"))
    charged: list[tuple[int, str]] = []
    with app.app_context():
        genai.save(
            store,
            {
                "image_service": "server",
                "server_url": SERVER,
                "server_size": "800",
                "openai_api_key": "sk-real-openai-key",
            },
        )
        assert fal.painting_key({}) == fal.DIRECT_ONLY
        client = fal.FalClient(fal.painting_key({}), charge=lambda c, m: charged.append((c, m)))
        client.generate("nano_banana", "a heron", refs=[REF], aspect="4:3")
        client.generate("gpt_image", "a heron", refs=[REF], aspect="4:3")
        client.generate("flux_schnell", "a heron", aspect="1:1")
    assert [c["url"] for c in sent] == [
        SERVER + "/images/edits",
        SERVER + "/images/edits",
        SERVER + "/images/generations",
    ]
    assert all("authorization" not in c["headers"] for c in sent)
    assert all(b"sk-real-openai-key" not in c["body"] for c in sent)
    assert b'"size": "800x800"' in sent[2]["body"]
    assert charged == [] and client.spent_cents == 0


def test_a_server_key_of_its_own_is_sent(app: Flask, sent: list[dict[str, Any]]) -> None:
    store = app.config["SETTINGS_STORE"]
    with app.app_context():
        genai.save(
            store, {"image_service": "server", "server_url": SERVER, "server_api_key": "local-k"}
        )
        fal.FalClient(fal.painting_key({})).generate("nano_banana", "p", refs=[REF])
    assert sent[0]["headers"]["authorization"] == "Bearer local-k"


def test_openai_still_paints_beside_a_saved_server(
    app: Flask, sent: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = app.config["SETTINGS_STORE"]
    to_openai: list[tuple[str, str]] = []

    def fake_post(url: str, body: bytes, content_type: str, key: str, timeout: float) -> Any:
        to_openai.append((url, key))
        return json.loads(PICTURE)

    monkeypatch.setattr(openai_images, "_post", fake_post)
    with app.app_context():
        genai.save(
            store,
            {"image_service": "openai", "server_url": SERVER, "openai_api_key": "sk-real"},
        )
        fal.FalClient(fal.painting_key({}), charge=lambda c, m: None).generate(
            "gpt_image", "p", refs=[REF]
        )
    assert to_openai == [("https://api.openai.com/v1/images/edits", "sk-real")]
    assert sent == []


def test_errors_name_the_server(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TESSERAE_IMAGE_SERVER_URL", SERVER)

    def refuse(*a: Any, **k: Any) -> Any:
        raise TimeoutError

    monkeypatch.setattr(image_server.urllib.request, "urlopen", refuse)
    with pytest.raises(image_server.ImageServerError, match="The image server took too long"):
        image_server.generate(image_server.NO_KEY, "p", refs=[REF])


def test_the_check_asks_the_server_for_its_models(
    sent: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TESSERAE_IMAGE_SERVER_URL", SERVER)
    ok, note = image_server.check()
    assert ok and [c["url"] for c in sent] == [SERVER + "/models"] and "sd-cpp-local" in note


def test_the_page_saves_the_server_and_check_uses_it(
    app: Flask, sent: list[dict[str, Any]]
) -> None:
    client = app.test_client()
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    page = client.get("/settings/genai").get_data(as_text=True)
    assert 'name="server_url"' in page and 'value="server"' in page
    resp = client.post(
        "/settings/genai/check-server",
        data={"server_url": "nas:1234/v1", "server_size": "800", "server_api_key": ""},
    )
    assert resp.status_code == 302 and "ok_server=1" in resp.location
    assert [c["url"] for c in sent] == ["http://nas:1234/v1/models"]
    vals = app.config["SETTINGS_STORE"].get_for_runtime("app", "image_server", image_server.FIELDS)
    assert vals["url"] == "http://nas:1234/v1" and int(vals["size"]) == 800
    client.post("/settings/genai", data={"image_service": "server"})
    page = client.get("/settings/genai").get_data(as_text=True)
    assert "In use" in page and "http://nas:1234/v1" in page


def test_a_model_and_time_limit_can_be_set(
    sent: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TESSERAE_IMAGE_SERVER_URL", SERVER)
    image_server.generate(image_server.NO_KEY, "p", refs=[REF])
    assert b'name="model"\r\n\r\ndefault' in sent[0]["body"]
    assert sent[0]["timeout"] == image_server.TIMEOUT_S
    monkeypatch.setenv("TESSERAE_IMAGE_SERVER_MODEL", "flux-2-klein")
    monkeypatch.setenv("TESSERAE_IMAGE_SERVER_TIMEOUT", "900")
    image_server.generate(image_server.NO_KEY, "p")
    assert b'"model": "flux-2-klein"' in sent[1]["body"] and sent[1]["timeout"] == 900
    monkeypatch.setenv("TESSERAE_IMAGE_SERVER_TIMEOUT", "5")
    assert image_server.time_limit() == 30


def test_the_page_saves_the_model_and_time_limit(app: Flask) -> None:
    client = app.test_client()
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    client.post(
        "/settings/genai",
        data={
            "image_service": "server",
            "server_url": SERVER,
            "server_size": "1024",
            "server_api_key": "",
            "server_model": "flux-2-klein",
            "server_timeout": "900",
        },
    )
    with app.app_context():
        assert image_server.model() == "flux-2-klein" and image_server.time_limit() == 900
    page = client.get("/settings/genai").get_data(as_text=True)
    assert "(flux-2-klein) at 1024 pixels" in page and "up to 900 seconds" in page
