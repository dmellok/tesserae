"""Native screens: a scene seen over time, for the preview.

The preview page can draw a scene at several moments, stepping the renderer's
own clock between them (the browser build's clock is virtual, so a frame at a
chosen time is the same frame every time). It lays the frames out in a grid on
one canvas; the server takes one screenshot of it and these functions cut it up
again and make either a contact sheet (each frame labelled with its time, the
parts that move outlined) or an animation.

Pure Pillow: nothing here needs a browser, so it is tested on its own.
"""

from __future__ import annotations

import io
import itertools
import math
from collections import deque

from PIL import Image, ImageChops, ImageDraw, ImageFont

# What an agent may ask for. Twelve frames of a 1280x800 glass are already a
# 5120x2400 screenshot; ten seconds is longer than any motion kind's period.
MAX_FRAMES = 12
MAX_SPAN_MS = 10_000
DEFAULT_SPAN_MS = 2_000

# The contact sheet is for looking at, so it stays a size a picture of it is
# read at: frames are scaled down to fit this width.
SHEET_MAX_W = 1600
LABEL_H = 22
GAP = 6
SHEET_BG = (32, 32, 32)
LABEL_FG = (235, 235, 235)
MARK = (255, 0, 200)
# Changes are found on a grid of this many glass pixels: fine enough for a
# small icon, coarse enough that the outlines stay few.
BLOCK = 8


def grid_cols(frames: int) -> int:
    """How many frames side by side, on the page and on the sheet."""
    return max(1, math.ceil(math.sqrt(frames)))


def frame_times(frames: int, span_ms: int) -> list[int]:
    """The time of each frame in ms after the first, evenly across the span.
    The preview page steps the clock to exactly these."""
    if frames <= 1:
        return [0]
    return [round(i * span_ms / (frames - 1)) for i in range(frames)]


def split_grid(png: bytes, w: int, h: int, frames: int) -> list[Image.Image]:
    """The frames out of the one screenshot the page was laid out as."""
    shot = Image.open(io.BytesIO(png)).convert("RGB")
    cols = grid_cols(frames)
    return [
        shot.crop(((i % cols) * w, (i // cols) * h, (i % cols + 1) * w, (i // cols + 1) * h))
        for i in range(frames)
    ]


def moving_regions(frames: list[Image.Image]) -> list[tuple[int, int, int, int]]:
    """The parts of the glass that change at any time in the span, as
    (x, y, w, h) boxes in glass pixels: everything that differs from the first
    frame in any later one, gathered into blocks and joined where they touch."""
    if len(frames) < 2:
        return []
    first = frames[0]
    mask = Image.new("L", first.size, 0)
    for other in frames[1:]:
        diff = ImageChops.difference(first, other).convert("L").point(lambda v: 255 if v else 0)
        mask = ImageChops.lighter(mask, diff)
    if mask.getbbox() is None:
        return []
    gw, gh = math.ceil(first.width / BLOCK), math.ceil(first.height / BLOCK)
    # A block is "on" when any pixel in it changed: its mean is then above 0
    # (one changed pixel of 64 at 255 is a mean of 3 or more).
    padded = Image.new("L", (gw * BLOCK, gh * BLOCK), 0)
    padded.paste(mask, (0, 0))
    px = padded.reduce(BLOCK).load()
    assert px is not None
    on = [[bool(px[x, y]) for x in range(gw)] for y in range(gh)]
    boxes: list[tuple[int, int, int, int]] = []
    seen = [[False] * gw for _ in range(gh)]
    for y0 in range(gh):
        for x0 in range(gw):
            if not on[y0][x0] or seen[y0][x0]:
                continue
            seen[y0][x0] = True
            todo = deque([(x0, y0)])
            lx, ly, hx, hy = x0, y0, x0, y0
            while todo:
                x, y = todo.popleft()
                lx, ly, hx, hy = min(lx, x), min(ly, y), max(hx, x), max(hy, y)
                # Neighbours one block away, corners included, so a part that
                # moves diagonally stays one region.
                for nx in range(x - 1, x + 2):
                    for ny in range(y - 1, y + 2):
                        if 0 <= nx < gw and 0 <= ny < gh and on[ny][nx] and not seen[ny][nx]:
                            seen[ny][nx] = True
                            todo.append((nx, ny))
            x1, y1 = lx * BLOCK, ly * BLOCK
            x2, y2 = min(first.width, (hx + 1) * BLOCK), min(first.height, (hy + 1) * BLOCK)
            boxes.append((x1, y1, x2 - x1, y2 - y1))
    boxes.sort(key=lambda b: (b[1], b[0]))
    return boxes


def _font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # an older Pillow has the one bitmap size only
        return ImageFont.load_default()


def contact_sheet(
    frames: list[Image.Image],
    times: list[int],
    regions: list[tuple[int, int, int, int]] | None = None,
) -> bytes:
    """One PNG: the frames in a grid, each with its time over it and, when
    `regions` is given, the parts that move outlined on every frame."""
    w, h = frames[0].size
    cols = grid_cols(len(frames))
    rows = math.ceil(len(frames) / cols)
    scale = min(1.0, (SHEET_MAX_W - GAP * (cols + 1)) / (cols * w))
    cw, ch = max(1, round(w * scale)), max(1, round(h * scale))
    sheet = Image.new("RGB", (GAP + cols * (cw + GAP), GAP + rows * (LABEL_H + ch + GAP)), SHEET_BG)
    draw = ImageDraw.Draw(sheet)
    font = _font(14)
    for i, (frame, at) in enumerate(zip(frames, times, strict=True)):
        x = GAP + (i % cols) * (cw + GAP)
        y = GAP + (i // cols) * (LABEL_H + ch + GAP)
        label = f"{i + 1}/{len(frames)}  t = {at} ms"
        draw.text((x + 2, y + 3), label, fill=LABEL_FG, font=font)
        cell = frame if scale == 1.0 else frame.resize((cw, ch), Image.Resampling.LANCZOS)
        sheet.paste(cell, (x, y + LABEL_H))
        for rx, ry, rw, rh in regions or []:
            box = (
                x + math.floor(rx * scale) - 1,
                y + LABEL_H + math.floor(ry * scale) - 1,
                x + math.ceil((rx + rw) * scale),
                y + LABEL_H + math.ceil((ry + rh) * scale),
            )
            draw.rectangle(box, outline=MARK, width=2)
    out = io.BytesIO()
    sheet.save(out, format="PNG")
    return out.getvalue()


def animation(frames: list[Image.Image], times: list[int]) -> bytes:
    """An animated GIF of the frames, each shown for the time to the next
    (the last for as long as the one before it), looping."""
    steps = [b - a for a, b in itertools.pairwise(times)] or [500]
    durations = [max(20, d) for d in steps]
    durations = [*durations, durations[-1]][: len(frames)]
    out = io.BytesIO()
    frames[0].save(
        out,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=durations,
        loop=0,
        disposal=1,
    )
    return out.getvalue()
