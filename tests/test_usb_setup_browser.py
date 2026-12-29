"""Exercise the browser handoff locally. No serial port or public site required."""

import os
import threading
from pathlib import Path

import pytest
from werkzeug.serving import make_server

from app.main import create_app

# Play the flasher at its real origin with every response intercepted. Try the
# wrong board before requesting the actual code, then leave the window open
# as though a firmware write were still in progress.
_FLASH = """
<script>
const board={kind:"esp32_client",mac:"02:00:00:01:02:03",paired:false};
addEventListener("message", ({data,ports})=>{
  if(data.type!=="tesserae:usb:start") return;
  const port=ports[0];
  window.server=data.server;
  port.onmessage=({data})=>{
    if(data.type==="tesserae:usb:cancel") window.cancelled=true;
    if(data.type!=="tesserae:usb:code") return;
    if(data.error && !window.rejected){
      window.rejected=true;
      port.postMessage({type:"tesserae:usb:pair",...board});
    } else window.code=data.code;
  };
  port.postMessage({type:"tesserae:usb:board",...board});
  port.postMessage({type:"tesserae:usb:pair",...board,mac:"02:00:00:01:02:04"});
});
opener.postMessage({type:"tesserae:usb:ready"},"*");
</script>
"""


def test_cancel_usb_setup_keeps_installer_open_and_revokes_code(tmp_path: Path) -> None:
    from playwright.sync_api import sync_playwright

    executable = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None
    with sync_playwright() as playwright:
        if not Path(executable or playwright.chromium.executable_path).exists():
            if os.environ.get("TESSERAE_REQUIRE_BROWSER_TESTS") == "1":
                pytest.fail("Chromium required")
            pytest.skip("Chromium unavailable")
        app = create_app(testing=True, data_root=tmp_path)
        app.config["BASE_URL_FN"] = lambda: "http://192.168.1.25:8765"
        app.config["SETTINGS_STORE"].patch_section("app", {"onboarded": True})
        server = make_server("127.0.0.1", 0, app, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            browser = playwright.chromium.launch(executable_path=executable)
            context = browser.new_context()
            context.set_default_timeout(6000)
            context.route(
                "https://tesserae.ink/**",
                lambda route: route.fulfill(content_type="text/html", body=_FLASH),
            )
            page = context.new_page()
            page.goto(f"http://127.0.0.1:{server.server_port}/displays")
            page.get_by_role("link", name="USB setup").click()
            with page.expect_popup() as popup:
                page.locator("#usb-open").click()
            flasher = popup.value
            flasher.wait_for_function("window.code && window.rejected")
            assert flasher.evaluate("window.server") == "http://192.168.1.25:8765"
            code = flasher.evaluate("window.code")
            assert len(code) == 6 and code not in page.locator(".usb").inner_text()
            with page.expect_response(
                lambda response: response.url.endswith("/usb/status") and response.status == 410
            ):
                page.locator("#usb-cancel").click()
            flasher.wait_for_function("window.cancelled")
            assert not app.config["PAIRING_STORE"].consume(
                code, board=("esp32_client", "020000010203")
            )
            browser.close()
        finally:
            server.shutdown()
            thread.join(timeout=5)
