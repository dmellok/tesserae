"""Crisp text (#682) in a real Chromium: with the switch on, black text on
white comes out in ink and paper only, with no grey edge pixels.

Linux only: Chromium takes anti-aliasing from fontconfig there and nowhere
else. CI runs this in the browser job, which sets
``TESSERAE_REQUIRE_BROWSER_TESTS``."""

from __future__ import annotations

import io
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from app import renderer
from app.renderer import RenderRequest, render_to_png

REPO = Path(__file__).resolve().parent.parent
WEB_FONT = REPO / "plugins" / "fonts_core" / "static" / "archivo" / "400.woff2"


def _chromium_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            return Path(p.chromium.executable_path).exists()
    except Exception:
        return False


_LINUX = sys.platform.startswith("linux")
_HAS_CHROMIUM = _LINUX and _chromium_available()
if _LINUX and not _HAS_CHROMIUM and os.environ.get("TESSERAE_REQUIRE_BROWSER_TESTS") == "1":
    raise RuntimeError(
        "Playwright Chromium is required; run playwright install --with-deps chromium"
    )
pytestmark = [
    pytest.mark.skipif(
        not _LINUX, reason="Chromium takes anti-aliasing from fontconfig only on Linux"
    ),
    pytest.mark.skipif(not _HAS_CHROMIUM, reason="Playwright Chromium not installed"),
]


class _Store:
    def __init__(self, on: bool) -> None:
        self.on = on

    def get_section(self, section: str) -> dict[str, Any]:
        return {"crisp_text": self.on}


def _page(tmp_path: Path, family: str) -> str:
    html = tmp_path / f"{family}.html"
    html.write_text(
        f"""<!doctype html><html><head><style>
@font-face {{ font-family: "Web"; src: url("{WEB_FONT.as_uri()}") format("woff2"); }}
html, body {{ margin: 0; background: #fff; }}
p {{ margin: 12px; color: #000; font: 28px/1.2 {family}; }}
</style></head><body>
<p>Living room 21.5&deg; Wednesday</p><p>Hamburgefonstiv 0123456789</p>
<script>
document.fonts.ready.then(() => {{ window.__tesseraeComposed = true; }});
</script></body></html>""",
        encoding="utf-8",
    )
    return html.as_uri()


def _greys(png: bytes) -> tuple[int, int]:
    """(grey pixels, ink pixels): grey is anything clearly between ink and paper."""
    img = Image.open(io.BytesIO(png)).convert("L")
    hist = img.histogram()
    return sum(hist[16:240]), sum(hist[:16])


@pytest.mark.parametrize("family", ['"Web"', "sans-serif"])
def test_crisp_text_draws_no_grey_edges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, family: str
) -> None:
    url = _page(tmp_path, family)
    req = RenderRequest(url=url, viewport_w=640, viewport_h=120, wait_until="load")

    monkeypatch.setattr(renderer, "_BOUND_SETTINGS", _Store(False))
    soft_grey, soft_ink = _greys(render_to_png(req))
    monkeypatch.setattr(renderer, "_BOUND_SETTINGS", _Store(True))
    crisp_grey, crisp_ink = _greys(render_to_png(req))

    # Something was drawn, and anti-aliased as usual with the switch off.
    assert soft_ink > 500 and crisp_ink > 500
    assert soft_grey > 300
    # With it on, the edges are ink or paper.
    assert crisp_grey < soft_grey / 20, (soft_grey, crisp_grey)
