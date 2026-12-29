"""Lift a painted subject from plain paper without cutting holes in white plumage."""

from __future__ import annotations

from typing import Any


def cutout(image: Any, *, threshold: int = 16, trim: float = 0.0, protect: Any = None) -> Any:
    """Keep existing alpha. Otherwise sample the mount, flood in from the
    edges, and recover the paint colours along the soft outer contour."""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter

    rgba = image.convert("RGBA")
    alpha = rgba.getchannel("A")
    if alpha.getextrema()[0] < 255:
        return rgba.crop(alpha.getbbox()) if alpha.getbbox() else rgba

    rgba.thumbnail((1200, 1200), Image.Resampling.LANCZOS)
    pixels = np.asarray(rgba.convert("RGB"), dtype=np.float32)
    border = np.concatenate([pixels[0], pixels[-1], pixels[:, 0], pixels[:, -1]])
    paper = np.median(border, axis=0)
    diff = np.max(np.abs(pixels - paper), axis=2)
    # All four edges share the one temporary rim. Interior whites bounded
    # by a fine dark outline stay intact, even on white paper.
    subject = diff > threshold
    if protect is not None:
        subject |= np.asarray(protect, dtype=bool)
    wall = np.pad(subject.astype("uint8"), 1)
    mask = Image.fromarray(wall).copy()
    ImageDraw.floodfill(mask, (0, 0), 2)
    inside = np.asarray(mask)[1:-1, 1:-1] != 2
    # Do not put a rectangular scan behind the caption when there is
    # no separable paper at the edges. A missing picture leaves the text.
    rim = np.concatenate([inside[0], inside[-1], inside[:, 0], inside[:, -1]])
    if inside.mean() > 0.88 or rim.mean() > 0.60:
        return Image.new("RGBA", (1, 1))
    hard = Image.fromarray(inside.astype("uint8") * 255)
    # Close tiny breaks and reject isolated flecks of paper grain.
    nearby = hard.filter(ImageFilter.BoxBlur(1))
    hard = nearby.point(lambda v: 255 if v >= 74 else 0)
    while trim > 0:
        hard = Image.blend(hard, hard.filter(ImageFilter.MinFilter(3)), min(trim, 1))
        trim -= 1
    soft = np.asarray(hard.filter(ImageFilter.GaussianBlur(0.68)), dtype=np.float32) / 255
    # Remove the old paper from the edge. Borrow interior paint at a
    # low-contrast edge rather than spreading the old ground onto a dark page.
    interior = hard.filter(ImageFilter.MinFilter(3))
    inner = Image.new("RGB", rgba.size)
    inner.paste(rgba, mask=interior)
    weight = np.asarray(interior.filter(ImageFilter.BoxBlur(2)), dtype=np.float32)
    colour = np.asarray(inner.filter(ImageFilter.BoxBlur(2)), dtype=np.float32)
    paint = colour * (255 / np.maximum(weight[:, :, None], 1))
    edge = np.where(weight > 5, np.clip((1 - soft) * 2, 0, 1), 0)
    rgb = pixels + (paint - pixels) * edge[:, :, None]
    rgba = Image.fromarray(np.clip(rgb, 0, 255).astype("uint8"))
    alpha = Image.fromarray(np.rint(soft * 255).astype("uint8"))
    rgba.putalpha(alpha)
    return rgba.crop(alpha.getbbox()) if alpha.getbbox() else rgba
