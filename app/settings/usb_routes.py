"""Admin USB setup and one-time browser handoff. The server never handles Wi-Fi credentials."""

from __future__ import annotations

from urllib.parse import urlsplit

from flask import current_app, jsonify, make_response, redirect, render_template, request, url_for
from werkzeug.wrappers import Response

from app import mac_claim
from app.auth import is_ha_ingress_request
from app.network import docker_bridge_ip_warning
from app.state.pairing_store import PairingStore, UsbSetup
from app.usb_setup import board_mac

from ._shared import bp, devices


@bp.get("/settings/devices/usb")
def usb_setup() -> Response | str:
    if request.args.get("from") == "onboarding":
        return redirect(url_for("onboarding.step", step="device", usb=1))
    return render_template(
        "usb_setup.html",
        bridge_warning=docker_bridge_ip_warning(),
        show_fuji=bool(current_app.config["PLUGIN_REGISTRY"].get("date_scenic")),
        onboarding=False,
    )


@bp.post("/settings/devices/usb/pair")
def usb_pair() -> Response:
    return _pair(request.get_json(silent=True))


def _expired() -> Response:
    return make_response(
        jsonify(error="This link was used, cancelled or expired. Create a new link in Tesserae."),
        410,
    )


@bp.post("/settings/devices/usb/link")
def usb_link() -> Response:
    body = request.get_json(silent=True)
    try:
        if not isinstance(body, dict) or not isinstance(server := body.get("server"), str):
            raise ValueError
        address = urlsplit(server)
        if (
            address.scheme not in ("http", "https")
            or not address.hostname
            or any(ch.isspace() or ch in "\\?#" for ch in server)
            or not server.isprintable()
            or address.username is not None
            or address.path
            or address.query
            or address.fragment
            or address.port == 0
        ):
            raise ValueError
    except ValueError:
        return make_response(jsonify(error="Check the server address."), 400)

    store: PairingStore = current_app.config["PAIRING_STORE"]
    # Never put an HA ingress session path on the clipboard. The add-on's
    # device-facing port can serve the standalone handoff on the LAN.
    path = url_for("auth.usb_continue")
    if is_ha_ingress_request() or "/hassio_ingress/" in path:
        base_url = current_app.config.get("BASE_URL_FN")
        base = str(base_url() or "").rstrip("/") if base_url else ""
        if not base:
            return make_response(
                jsonify(error="Open Tesserae directly on your network to create a link."), 400
            )
        path = base + "/api/v1/usb/continue"
    link = store.usb_link(server, body.get("welcome") is True)
    response = jsonify(path=path, token=link.key, ticket=link.setup.ticket)
    response.cache_control.no_store = True
    return response


@bp.get("/api/v1/usb/continue")
def usb_continue() -> Response:
    # This public landing page has no user, settings or board data. Only
    # an explicit action in a compatible browser redeems the URL fragment.
    response = make_response(render_template("usb_continue.html"))
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    )
    response.cache_control.no_store = True
    return response


@bp.post("/api/v1/usb/continue")
def usb_redeem() -> Response:
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get("key"), str):
        return _expired()
    store: PairingStore = current_app.config["PAIRING_STORE"]
    key = body["key"]
    if body.get("action") == "claim":
        claimed = store.claim_usb_link(key)
        if not claimed:
            return _expired()
        server, grant = claimed
        response = jsonify(server=server, grant=grant)
        response.cache_control.no_store = True
        return response
    if body.get("action") == "pair" and store.usb_link_valid(key):
        return _pair(body, grant=key)
    return _expired()


def _pair(body: object, *, grant: str | None = None) -> Response:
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
    if grant is not None:
        bound = store.bind_usb_link(grant, kind.id, mac)
        if bound is None:
            return _expired()
        response = jsonify(code=bound.code, name=kind.name)
    else:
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
    kind = devices().get(setup.kind) if setup.kind else None
    response = jsonify(
        name=kind.name if kind else None,
        mac=setup.mac,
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
