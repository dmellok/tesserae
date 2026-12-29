"""Session-authenticated USB setup. The server never handles Wi-Fi credentials."""

from __future__ import annotations

from flask import current_app, jsonify, make_response, render_template, request, url_for
from werkzeug.wrappers import Response

from app import mac_claim
from app.network import docker_bridge_ip_warning
from app.state.pairing_store import PairingStore, UsbSetup
from app.usb_setup import board_mac

from ._shared import bp, devices


@bp.get("/settings/devices/usb")
def usb_setup() -> str:
    return render_template(
        "usb_setup.html",
        bridge_warning=docker_bridge_ip_warning(),
        show_fuji=bool(current_app.config["PLUGIN_REGISTRY"].get("date_scenic")),
        onboarding=request.args.get("from") == "onboarding",
    )


@bp.post("/settings/devices/usb/pair")
def usb_pair() -> Response:
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get("kind"), str):
        return make_response(jsonify(error="Read the board over USB first."), 400)
    kind = devices().get(body["kind"])
    mac = board_mac(body.get("mac"))
    if (
        not kind
        or kind.kind_of
        or not mac
        or kind.manifest.get("_catalog_entry", {}).get("protocol", kind.id)
        not in ("esp32_client", "esp32_bw_client")
    ):
        return make_response(
            jsonify(
                error="This board is not supported by USB setup on this server. Check the firmware and server versions."
            ),
            422,
        )
    if any(d.kind_of and board_mac(d.manifest.get("mac")) == mac for d in devices().all()):
        return make_response(
            jsonify(
                error="This display already belongs to this server. Open its display settings to reconnect it."
            ),
            409,
        )
    store: PairingStore = current_app.config["PAIRING_STORE"]
    setup = UsbSetup(kind.id, mac, body.get("welcome") is True)
    record = store.issue(owner_key="usb:" + mac, usb=setup)
    response = jsonify(ticket=setup.ticket, code=record.code, name=kind.name)
    response.cache_control.no_store = True
    return response


@bp.post("/settings/devices/usb/status")
def usb_status() -> Response:
    body = request.get_json(silent=True)
    store: PairingStore = current_app.config["PAIRING_STORE"]
    setup = (
        store.usb_progress(str(body.get("ticket") or ""), cancel=body.get("cancel") is True)
        if isinstance(body, dict)
        else None
    )
    if not setup:
        return make_response(
            jsonify(
                error="Setup expired or was cancelled. Reconnect over USB without flashing again."
            ),
            410,
        )
    device = devices().get(setup.device_id) if setup.device_id else None
    if device and board_mac(device.manifest.get("mac")) != setup.mac:
        device = None
    response = jsonify(
        connected=bool(device and mac_claim.is_closed(device)),
        registered=bool(device),
        frame=setup.frame if setup.welcome or not device else "off",
        display=url_for("auth.device_page", instance_id=device.id) if device else None,
        preview=url_for("renders", filename=setup.digest + ".png", w=640)
        if device and setup.digest
        else None,
        dashboard=url_for("pages.edit", page_id=setup.page_id)
        if device and setup.page_id
        else None,
    )
    response.cache_control.no_store = True
    return response
