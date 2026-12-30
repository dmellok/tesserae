"""Deliver a manual send to a screen drawing a native control panel."""

from __future__ import annotations

import logging
from collections.abc import Iterable

from flask import current_app

from app.push import PushResult

logger = logging.getLogger(__name__)


def _fitted_for_control_panel(
    original: bytes,
    w: int,
    h: int,
    fit: str | None,
    rotate: str | None,
    framing: dict[str, float] | None,
) -> bytes:
    """An uploaded picture as the Send page's options say, for a glass of
    `w` by `h`: the same turn, fit and chosen part a frame would get, at the
    shape the control panel lies in and not the frame's."""
    import io

    from PIL import Image

    from app.image_upload import orient_for_panel
    from app.push import _apply_framing
    from app.quantizer import fit_to_panel

    turned = orient_for_panel(original, rotate=rotate, target_w=w, target_h=h)
    if framing:
        return _apply_framing(turned, {"w": w, "h": h}, framing)
    with Image.open(io.BytesIO(turned)) as img:
        fitted = fit_to_panel(img, target_w=w, target_h=h, scale=fit or "fit")
    out = io.BytesIO()
    fitted.save(out, format="PNG")
    return out.getvalue()


def show_on_panels(
    targets: Iterable[str],
    result: PushResult,
    original: bytes | None = None,
    *,
    dashboard: bool = False,
    fit: str | None = None,
    rotate: str | None = None,
    framing: dict[str, float] | None = None,
    hold_minutes: int | None = None,
) -> None:
    """Native screens fetch scenes instead of frames. Show a temporary picture
    on each selected panel without changing its saved scene or timetable."""
    from app import native_routes

    registry = current_app.config.get("DEVICE_REGISTRY")
    if registry is None or not native_routes.is_on():
        return
    for did in targets:
        device = registry.get(did)
        if device is None or not native_routes.device_enabled(device):
            continue
        try:
            raw = original
            if raw is None:
                # The aggregate digest is only the first panel size. A different
                # target may even have device-specific values on the same page.
                digest = result.compositions.get(did) if dashboard else result.composition_digest
                if not digest:
                    continue
                raw = (
                    current_app.config["PUSH_MANAGER"]._renders_dir / f"{digest}.png"
                ).read_bytes()
            if original is not None or dashboard:
                w, h = native_routes.sent_size(device)
                raw = _fitted_for_control_panel(raw, w, h, fit, rotate, framing)
            if not native_routes.show_sent(
                device, raw, stays_s=hold_minutes * 60 if hold_minutes else None
            ):
                logger.warning("send: could not show the picture on panel %s", did)
        except Exception:
            logger.exception("send: could not show the picture on panel %s", did)
