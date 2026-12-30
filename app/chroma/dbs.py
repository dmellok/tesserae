# SPDX-License-Identifier: MIT
# PicPak 16-shade adaptation by varanu5. See MIT_NOTICE below for the original work.
"""Direct Binary Search for 16-shade BWRY profiles."""

from __future__ import annotations

import ctypes
import io
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import numpy as np
import numpy.typing as npt
from PIL import Image, ImageCms, ImageOps

from app.chroma import Model, Profile

HERE = Path(__file__).resolve().parent
H, W = 300, 400

Ladders = tuple[np.ndarray, np.ndarray, np.ndarray]

# The eye. The pattern is made for about 17 cm, closer than anyone looks.
DOTS_PER_DEGREE = 14
LIGHTNESS_WEIGHT = 131.6 * 11**0.3188 / 100  # lightness errors against color errors

RGB_TO_XYZ = np.array(
    [[0.4124, 0.3576, 0.1805], [0.2126, 0.7152, 0.0722], [0.0193, 0.1192, 0.9505]]
)
XYZ_TO_RGB = np.array(
    [
        [3.2404542, -1.5371385, -0.4985314],
        [-0.9692660, 1.8760108, 0.0415560],
        [0.0556434, -0.2040259, 1.0572252],
    ]
)
D65 = np.array([0.95047, 1.0, 1.08883])


# ---- color
# Three forms of the same thing: `lab` is CIELAB, `n` is XYZ divided by the white's (1 = all light
# reflected), `light` is linear sRGB.


def lab_from_n(n: np.ndarray) -> np.ndarray:
    f = np.where(n > 216 / 24389, np.cbrt(np.maximum(n, 1e-9)), (24389 / 27 * n + 16) / 116)
    x, y, z = f[..., 0], f[..., 1], f[..., 2]
    return np.stack([116 * y - 16, 500 * (x - y), 200 * (y - z)], -1)


def n_from_lab(lab: npt.ArrayLike) -> np.ndarray:
    lab = np.asarray(lab, float)
    y = (lab[..., 0] + 16) / 116
    f = np.stack([y + lab[..., 1] / 500, y, y - lab[..., 2] / 200], -1)
    return np.asarray(np.where(f > 6 / 29, f**3, 3 * (6 / 29) ** 2 * (f - 4 / 29)))


def light_from_n(n: np.ndarray) -> np.ndarray:
    return np.asarray((n * D65) @ XYZ_TO_RGB.T)


def without_glass(n: np.ndarray, model: Model) -> np.ndarray:
    """What the ink itself reflects, from what is seen through the glass."""
    return np.asarray(n / (model.surface * (1 - model.scatter) + model.scatter * n))


def through_glass(n: np.ndarray, model: Model) -> np.ndarray:
    """The way back: what an even area of this ink shows."""
    return np.asarray(model.surface * (1 - model.scatter) * n / (1 - model.scatter * n))


# ---- the photo


def _prepare(image: Image.Image) -> np.ndarray:
    """The renderer has already sized and oriented the physical frame."""
    profile = image.info.get("icc_profile")
    image = ImageOps.exif_transpose(image)
    if "A" in image.getbands() or "transparency" in image.info or image.mode == "P":
        image = image.convert("RGBA")
        image = Image.alpha_composite(Image.new("RGBA", image.size, "white"), image).convert("RGB")
    if profile and image.mode == "RGB":
        converted = ImageCms.profileToProfile(
            image, ImageCms.ImageCmsProfile(io.BytesIO(profile)), ImageCms.createProfile("sRGB")
        )
        if converted is None:
            raise ValueError("Could not convert embedded colour profile")
        image = converted
    c = np.asarray(image.convert("RGB"), np.float32) / 255
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4).astype(np.float32)


def tone(light: np.ndarray, model: Model) -> np.ndarray:
    """Fit the photo to the measured black and white points."""
    black, white = light_from_n(n_from_lab([model.black_lab, model.white_lab]))
    luma = np.array([0.299, 0.587, 0.114])
    lift = (black @ luma) / (white @ luma)
    out = white * (lift + (1 - lift) * light.astype(float))

    def lightness(y: np.ndarray) -> np.ndarray:
        return lab_from_n(np.asarray(y)[..., None].repeat(3, -1))[..., 0]

    L = lightness(np.maximum(out @ RGB_TO_XYZ[1], 0))
    darkest = lightness(lift * white @ RGB_TO_XYZ[1])
    fade = (
        np.clip(1 - (L - darkest) / (model.shadow_end - darkest), 0, 1) ** 2
    )  # the deepest shadows end on the black ink
    return np.asarray((out + (black - lift * white) * fade[..., None]).astype(np.float32))


# ---- blurs: the glass and the eye


def blur(a: np.ndarray, sigma: float) -> np.ndarray:
    """Gaussian blur of an (h, w, channels) picture. It wraps around at the edges, hence `widen`."""
    h, w = a.shape[:2]
    fx, fy = np.fft.rfftfreq(w)[None], np.fft.fftfreq(h)[:, None]
    response = np.exp(-2 * (np.pi * sigma) ** 2 * (fx**2 + fy**2))
    return np.fft.irfft2(np.fft.rfft2(a, axes=(0, 1)) * response[..., None], (h, w), axes=(0, 1))


def widen(a: np.ndarray) -> np.ndarray:
    return np.pad(a, ((24, 26), (24, 24), (0, 0)), mode="edge")


def unwiden(a: np.ndarray) -> np.ndarray:
    return a[24 : 24 + H, 24 : 24 + W]


def eye(response: Callable[[np.ndarray], np.ndarray], most: int) -> tuple[np.ndarray, int]:
    """One eye channel's blur, correlated with itself: a (2R+1, 2R+1) table, and R.

    response: cycles per degree -> 0..1. most: where to cut the blur off at the latest, in dots."""
    cycles = np.hypot(*np.meshgrid(np.fft.fftfreq(256), np.fft.fftfreq(256))) * DOTS_PER_DEGREE
    spot = np.fft.fftshift(np.real(np.fft.ifft2(response(cycles))))
    faint = np.argmax(spot[128, 128:] / spot[128, 128] < 0.001)
    R = min(most, max(2, int(faint)))
    r = np.hypot(*np.mgrid[-128:128, -128:128])
    spot = np.where(r < R, spot * np.cos(0.5 * np.pi * r / R) ** 2, 0)
    spot /= spot.sum()
    table = np.fft.fftshift(np.real(np.fft.ifft2(np.abs(np.fft.fft2(np.fft.ifftshift(spot))) ** 2)))
    R *= 2
    return np.ascontiguousarray(table[128 - R : 129 + R, 128 - R : 129 + R]), R


# Lightness: Nasanen 1984, at 11 cd/m2. Color: after Mullen 1985 (0.419), but sharper, because at
# 0.419 the colored dots clump into mazes.
EYE_LIGHTNESS = eye(lambda f: np.exp(-f / (0.525 * np.log(11) + 3.91)), 13)
EYE_COLOR = eye(lambda f: np.exp(-0.27 * f), 32)


# ---- which shades, and which color to aim for

SOLID_DISTANCE = 3.0  # CIELAB distance to the nearest measured ink


def _ladders(shade_ids: np.ndarray) -> Ladders:
    """Group the sorted palette by the high nibble of each physical shade ID."""
    family = shade_ids >> 4
    grey, red, yellow, dark_red = (np.flatnonzero(family == i) for i in range(4))
    reds = np.concatenate([red[::-1], dark_red])  # orange through red to burgundy
    if min(len(grey), len(yellow), len(reds)) < 2:
        raise ValueError("Expected at least two shades per colour ladder")
    return grey, yellow, reds


def offered(lab: np.ndarray, L: np.ndarray, ab: np.ndarray, ladders: Ladders) -> np.ndarray:
    """The shades each dot may take, as bits: from each ladder the two around the dot's lightness and
    the next darker one. Each dot looks them up at a slightly different lightness (+-1.5), so that the
    list never changes along a visible line."""
    h, w = L.shape
    y, x = np.mgrid[0:h, 0:w]
    scatter = (52.9829189 * ((0.06711056 * x + 0.00583715 * y) % 1)) % 1
    L = L + 1.5 * (2 * scatter - 1)
    bits = np.zeros((h, w), np.uint64)
    for shades in ladders:
        if lab[shades[0], 0] < lab[shades[-1], 0]:
            shades = shades[::-1]  # light to dark
        best, pick = np.full((h, w), np.inf), np.zeros((h, w), int)
        for i in range(len(shades) - 1):  # the step of the ladder nearest to the dot's color
            a, b = lab[shades[i]], lab[shades[i + 1]]
            outside = np.maximum(np.maximum(min(a[0], b[0]) - L, L - max(a[0], b[0])), 0)
            height = b[0] - a[0] if abs(b[0] - a[0]) > 1e-6 else 1e-6
            t = np.clip((L - a[0]) / height, 0, 1)[..., None]
            distance = outside * 1e3 + np.linalg.norm(ab - (a[1:] + t * (b[1:] - a[1:])), axis=-1)
            pick = np.where(distance < best, i, pick)
            best = np.minimum(distance, best)
        for step in range(3):
            shade = shades[np.minimum(pick + step, len(shades) - 1)]
            bits |= np.uint64(1) << shade.astype(np.uint64)
    return bits


def ladder_color(lab: np.ndarray, shades: np.ndarray, L: np.ndarray) -> np.ndarray:
    """The color (a*, b*) that a ladder has at each dot's lightness."""
    t = lab[shades]
    t = t[np.lexsort(t.T[::-1])]
    return np.stack([np.interp(L, t[:, 0], t[:, c]) for c in (1, 2)], -1)


def aim(lab: np.ndarray, L: np.ndarray, ab: np.ndarray, ladders: Ladders) -> np.ndarray:
    """The color to aim for (a*, b*): the photo's, minus what would only show as specks or as the wrong hue."""

    def dot(p: np.ndarray, q: np.ndarray) -> np.ndarray:
        return np.asarray((p * q).sum(-1))

    def cross(p: np.ndarray, q: np.ndarray) -> np.ndarray:
        return np.asarray(p[..., 0] * q[..., 1] - p[..., 1] * q[..., 0])

    # The color as grey + wy x yellow + wr x red, neither below 0
    grey, yellow, red = (ladder_color(lab, shades, L) for shades in ladders)
    yellow, red = yellow - grey, red - grey
    tint = ab - grey
    det = cross(yellow, red)
    det = np.where(np.abs(det) < 1e-6, 1e-6, det)
    wy, wr = cross(tint, red) / det, cross(yellow, tint) / det
    no_yellow, no_red = wy < 0, wr < 0
    only_yellow = np.maximum(dot(tint, yellow) / dot(yellow, yellow), 0)
    only_red = np.maximum(dot(tint, red) / dot(red, red), 0)
    wy, wr = (
        np.where(no_yellow, 0, np.where(no_red, only_yellow, wy)),
        np.where(no_red, 0, np.where(no_yellow, only_red, wr)),
    )

    # A tint that needs under 20 % colored dots fades out (gone at 8 %): so few dots read as specks
    # on grey, not as a tint.
    k = np.exp(-0.5 * (np.arange(-6, 7) / 2.0) ** 2)
    k /= k.sum()
    share = np.pad(wy + wr, 6, mode="edge")
    for axis in (1, 0):
        share = np.apply_along_axis(lambda v: np.convolve(v, k, "valid"), axis, share)
    keep = np.clip((share - 0.08) / 0.12, 0, 1)
    ab = ab - (1 - keep)[..., None] * (wy[..., None] * yellow + wr[..., None] * red)

    # Red dots are there for redness only. In the darks they are also the yellowest shades, and
    # brown skin came out red. So: no yellower than yellow and red give at this redness.
    yellow, red = yellow + grey, red + grey
    w = np.clip(
        (ab[..., 0] - yellow[..., 0]) / np.maximum(red[..., 0] - yellow[..., 0], 1e-3), 0, 1
    )
    most = (1 - w) * yellow[..., 1] + w * red[..., 1]
    return np.stack([ab[..., 0], np.minimum(ab[..., 1], most)], -1)


# ---- the search


@lru_cache(maxsize=1)
def _library() -> Any:
    """Prefer a packaged search library. Build in a temporary directory for local use."""
    built = HERE / "search.so"
    if built.is_file():
        f = ctypes.CDLL(str(built)).search
    else:
        with TemporaryDirectory() as folder:
            built = Path(folder) / "search.so"
            try:
                subprocess.run(
                    ["cc", "-O3", "-shared", "-fPIC", "-o", built, HERE / "search.c", "-lm"],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
            except FileNotFoundError as exc:
                raise RuntimeError(
                    "Install a C compiler or bundle search.so alongside dbs.py"
                ) from exc
            except subprocess.CalledProcessError as exc:
                raise RuntimeError(f"Could not compile search.c: {exc.stderr.strip()}") from exc
            f = ctypes.CDLL(str(built)).search

    def array(kind: type) -> Any:
        return np.ctypeslib.ndpointer(kind, flags="C")

    doubles, integer = array(np.float64), ctypes.c_int
    f.restype = integer
    f.argtypes = [
        doubles,
        doubles,
        integer,  # shade, pair, how many shades
        array(np.uint8),
        array(np.int32),  # the pattern, the visiting order
        integer,
        integer,  # height, width
        doubles,
        integer,
        doubles,
        integer,  # the eye: lightness, color
        integer,
        array(np.uint64),  # rounds, the shades each dot may take
        doubles,
        doubles,
    ]  # what light does to the error, the goal
    return f


def _calibration(profile: Profile) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    data = profile.data
    ids = np.asarray(data["shade_ids"])
    if (
        ids.shape != (16,)
        or ids.dtype.kind not in "iu"
        or len(np.unique(ids)) != 16
        or ids.min() < 0
        or ids.max() > 0x3F
        or 48 in ids
    ):
        raise ValueError("Expected 16 distinct shade IDs, using 16 for the shared red")
    lab = np.asarray(data["indexed_lab"], dtype=np.float64)
    if lab.shape != (16, 3) or not np.isfinite(lab).all():
        raise ValueError("Expected 16 finite Lab measurements")
    pair = np.asarray(data["pair_1e5"])
    if (
        pair.shape != (16, 16, 3)
        or pair.dtype.kind not in "iu"
        or pair.min() < -32768
        or pair.max() > 32767
    ):
        raise ValueError("Expected 16 × 16 signed XYZ corrections")
    # Preserve the original tie-breaking order, then map back to firmware indices.
    order = np.argsort(ids).astype(np.uint8)
    return lab[order], ids[order], pair[np.ix_(order, order)] / 100000, order


def lab_slope(light: np.ndarray) -> np.ndarray:
    """For each dot, how a small change of its light changes lightness and color: (dots, 3, 3)."""
    x = light @ RGB_TO_XYZ.T / D65
    d = np.where(x > 0.008856, np.maximum(x, 1e-12) ** (-2 / 3) / 3, 7.787) / D65
    J = np.zeros((len(light), 3, 3))
    J[:, 0, 1] = 116 * LIGHTNESS_WEIGHT * d[:, 1]
    J[:, 1, 0], J[:, 1, 1] = 500 * d[:, 0], -500 * d[:, 1]
    J[:, 2, 1], J[:, 2, 2] = 200 * d[:, 1], -200 * d[:, 2]
    return np.asarray(J @ RGB_TO_XYZ)


def glass_gain(reflected: np.ndarray, model: Model) -> np.ndarray:
    """What each dot shows through the glass, per unit of light it reflects: light bounces between
    ink and surface, and spreads."""
    R = widen(reflected)
    bounce = total = R
    for _ in range(3):
        last, bounce = bounce, R * model.scatter * blur(bounce, model.glass_blur)
        total = total + bounce
    q = np.clip(
        bounce / np.maximum(last, 1e-12), 0, 0.95
    )  # the bounces after the third, summed as a series
    return np.asarray(
        model.surface * (1 - model.scatter) * unwiden((total + bounce * q / (1 - q)) / R)
    )


def _nearby(mask: np.ndarray, radius: int, minimum: int = 1) -> np.ndarray:
    """Find dots with at least the requested number of matches in a square neighbourhood."""
    size = 2 * radius + 1
    windows = np.lib.stride_tricks.sliding_window_view(np.pad(mask, radius), (size, size))
    return np.asarray(windows.sum(axis=(-2, -1)) >= minimum)


def _keep_solids(
    bits: np.ndarray, light: np.ndarray, target: np.ndarray, lab: np.ndarray, grey: np.ndarray
) -> None:
    """Protect printable backgrounds and neutral lettering from the photo search."""
    # Find exact 3 by 3 blocks in the source, before fitting the photo to the
    # measured inks. A run of three equal pixels must span three equal rows.
    across = (light[:, 1:] == light[:, :-1]).all(axis=-1)
    rows = across[:, :-1] & across[:, 1:]
    down = (light[1:, :-2] == light[:-1, :-2]).all(axis=-1)
    blocks = rows[:-2] & rows[1:-1] & rows[2:] & down[:-1] & down[1:]

    # Upscaled photos contain small constant patches. Require the same colour
    # at 1% of the frame's block centres before treating it as a graphic.
    minimum = max(1, bits.size // 100)
    if blocks.sum() < minimum:
        return
    colours, first, counts = np.unique(
        light[1:-1, 1:-1][blocks], axis=0, return_index=True, return_counts=True
    )
    targets = target[1:-1, 1:-1][blocks]
    # Require two nearby blocks. A lone 3 by 3 highlight in an embedded
    # photo can have the same colour as a large dashboard background.
    flat = _nearby(np.pad(blocks, 1), 3, minimum=2)
    neutral = np.zeros(bits.shape, dtype=bool)
    for i in np.flatnonzero(counts >= minimum):
        colour = colours[i]
        distance = np.linalg.norm(lab - targets[first[i]], axis=1)
        shade = int(distance.argmin())
        # The tone curve maps pure black to the panel's black point, which
        # can differ from the measured black swatch by more than 3 Lab units.
        if distance[shade] > SOLID_DISTANCE and colour.any():
            continue
        # Include narrow gaps inside letters and the edges of each block.
        match = flat & (light == colour).all(axis=-1)
        bits[match] = 1 << shade
        if shade in grey:
            neutral |= match

    if not neutral.any():
        return
    # Keep antialiased neutral edges on the grey ladder. Coloured inks
    # otherwise appear as ochre specks on black lettering.
    edge = _nearby(neutral, 2) & (np.linalg.norm(target[..., 1:], axis=-1) < 5)
    greys = np.bitwise_or.reduce(np.uint64(1) << grey.astype(np.uint64))
    bits[edge & ((bits & greys) != 0)] &= greys


def _encode(
    light: np.ndarray, lab: np.ndarray, shade_ids: np.ndarray, pair: np.ndarray, model: Model
) -> np.ndarray:
    """Use the same 16 measured shades for tint mapping and search."""
    search = _library()
    ladders = _ladders(shade_ids)
    shade = without_glass(n_from_lab(lab), model)
    target = lab_from_n((tone(light, model) @ np.linalg.inv(XYZ_TO_RGB).T) / D65)
    L, ab = target[..., 0], target[..., 1:]
    bits = offered(lab, L, ab, ladders)
    _keep_solids(bits, light, target, lab, ladders[0])
    if not bits.all():
        raise ValueError("Empty set of candidate shades")
    wanted = np.concatenate([L[..., None], aim(lab, L, ab, ladders)], -1)
    order = np.random.default_rng(20260809).permutation(H * W).astype(np.int32)
    noise = np.random.default_rng(1).normal(0, 4, (H, W, 1)) * [1, 0, 0]

    def reflected(s: np.ndarray) -> np.ndarray:
        """What every dot reflects, the shift from its 4 neighbors included."""
        q = np.pad(s, 1, mode="edge")
        sides = q[:-2, 1:-1], q[2:, 1:-1], q[1:-1, :-2], q[1:-1, 2:]
        return np.asarray(np.clip(shade[s] + sum(pair[s, side] for side in sides), 1e-4, 1))

    def place() -> np.ndarray:
        """The dots for `wanted`: the nearest shade plus noise to start from, then the search."""
        start = wanted + noise
        best = np.full((H, W), np.inf)
        s = np.zeros((H, W), dtype=np.uint8)
        for i, colour in enumerate(lab):
            distance = ((start - colour) ** 2).sum(-1)
            improve = ((bits & (1 << i)) != 0) & (distance < best)
            s[improve] = i
            best[improve] = distance[improve]
        goal_light = (
            light_from_n(n_from_lab(wanted)).astype(np.float32).astype(float).reshape(-1, 3)
        )
        slope = lab_slope(goal_light)
        goal = np.einsum("nij,nj->ni", slope, goal_light)
        for _ in range(3):  # the glass depends on the pattern, so look again each time
            gain = glass_gain(reflected(s), model).reshape(-1, 3)
            M = np.ascontiguousarray(np.einsum("nij,jk,nk->nik", slope, XYZ_TO_RGB * D65, gain))
            if (
                search(
                    shade,
                    pair,
                    len(lab),
                    s,
                    order,
                    H,
                    W,
                    *EYE_LIGHTNESS,
                    *EYE_COLOR,
                    6,
                    bits.reshape(-1),
                    M,
                    goal,
                )
                < 0
            ):
                raise MemoryError
        return s

    s = place()
    # The search trades a little redness for less grain. So once more, asking for what is missing.
    shown = lab_from_n(through_glass(unwiden(blur(widen(reflected(s)), 4)), model))
    asked = lab_from_n(unwiden(blur(widen(n_from_lab(wanted)), 4)))
    wanted[..., 1] += np.clip(asked[..., 1] - shown[..., 1], 0, 12)
    return place()


@dataclass(frozen=True)
class Frame:
    """Top-down 400 × 300 palette indices."""

    indices: np.ndarray

    def pack(self, *, vflip: bool = True) -> bytes:
        """Return the raw 4-bit payload, left pixel first in the high nibble."""
        pixels = self.indices
        if pixels.shape != (H, W) or pixels.dtype != np.uint8 or pixels.max() > 15:
            raise ValueError("Expected 400 × 300 indices in the range 0 to 15")
        if vflip:
            pixels = pixels[::-1]
        return bytes((pixels[:, ::2] << 4) | pixels[:, 1::2])


def render(image: Image.Image, profile: Profile) -> Frame:
    if image.size != (W, H):
        raise ValueError("Chroma requires a 400 × 300 physical frame")
    lab, ids, pair, palette_order = _calibration(profile)
    dots = _encode(_prepare(image), lab, ids, pair, profile.model)
    return Frame(palette_order[dots])


# Covers the original encoder, C search and panel calibration data.
MIT_NOTICE = """MIT License

Copyright (c) 2026 Janos P Toth

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""
