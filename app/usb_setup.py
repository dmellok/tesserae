"""First wake for an ESP display paired from the USB setup wizard."""

from __future__ import annotations

import re
import threading
import uuid
from typing import Any

from flask import Flask, current_app

from app.device_loader import Device
from app.device_service import usable_mac
from app.push import DELIVERED_STATUSES
from app.state.pairing_store import PairingStore, UsbSetup
from app.welcome import welcome_page


def board_mac(value: Any) -> str:
    mac = (usable_mac(value) or "").lower().replace(":", "").replace("-", "")
    return mac if re.fullmatch("[0-9a-f]{12}", mac) else ""


def _welcome(app: Flask, setup: UsbSetup, done: threading.Event) -> None:
    try:
        with app.app_context():
            registry = app.config["DEVICE_REGISTRY"]
            device = registry.get(setup.device_id)
            if not device or board_mac(device.manifest.get("mac")) != setup.mac:
                setup.frame = "failed"
                return
            page = welcome_page(
                uuid.uuid4().hex[:12],
                device,
                registry,
                app.config["SETTINGS_STORE"],
                app.config["PLUGIN_REGISTRY"],
            )
            app.config["PAGE_STORE"].save(page)
            setup.page_id = page.id
            result = app.config["PUSH_MANAGER"].push(page.id, device_ids={device.id})
            setup.digest = result.composition_digest or ""
            setup.frame = "sent" if result.status in DELIVERED_STATUSES else "failed"
    except Exception:
        app.logger.exception("Could not prepare USB welcome dashboard for %s", setup.device_id)
        setup.frame = "failed"
    finally:
        done.set()


def welcome_on_first_frame(device: Device) -> None:
    """Start only after the board has received and used its own token.

    A battery panel can sleep straight after this GET. Give it a chance to
    collect the dashboard immediately, but leave slow renders for its next wake.
    """
    store: PairingStore | None = current_app.config.get("PAIRING_STORE")
    if store is None:
        return
    setup = store.take_welcome(device.id, board_mac(device.manifest.get("mac")))
    if not setup:
        return
    done = threading.Event()
    app = current_app._get_current_object()  # type: ignore[attr-defined]
    try:
        threading.Thread(
            target=_welcome, args=(app, setup, done), daemon=True, name="usb-welcome"
        ).start()
    except RuntimeError:
        setup.frame = "failed"
        return
    done.wait(4)
