"""Perceptual DBS for 400 × 300 BWRY displays with 16 indexed shades."""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageEnhance


@dataclass(frozen=True)
class Model:
    waveform: str
    profiles: dict[str, int]
    black_lab: list[float]
    white_lab: list[float]
    shadow_end: float
    surface: float
    scatter: float
    glass_blur: float


@dataclass(frozen=True)
class Profile:
    model: Model
    data: dict[str, Any]


@lru_cache(maxsize=16)
def load_profile(directory: Path, panel: str) -> Profile:
    """Resolve a panel within the device adapter's calibration directory."""
    model = Model(**json.loads((directory / "model.json").read_text(encoding="utf-8")))
    if panel not in model.profiles:
        raise ValueError("Invalid Chroma calibration")
    path = directory / f"profile_{panel.lower()}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    if data["panel"] != panel or data["waveform"] != model.waveform:
        raise ValueError(f"Panel or waveform mismatch in {path.name}")
    if "tone" in data:
        tone = data["tone"]
        black = data["indexed_lab"][tone["black_index"]]
        white = data["indexed_lab"][tone["white_index"]]
        if not black[0] < tone["shadow_end"] < white[0]:
            raise ValueError(f"Invalid shadow range in {path.name}")
        model = replace(model, black_lab=black, white_lab=white, shadow_end=tone["shadow_end"])
    return Profile(model, data)


LIMITS = {"exposure": (-100, 100), "contrast": (0, 200), "saturation": (0, 200)}


COMPILER_HELP = (
    "Photo mode needs a working C compiler. Install Xcode Command Line Tools on macOS "
    "or GCC and the C development headers on Linux, or use the Tesserae Docker image. "
    "4 Colors is still available."
)


def encoder_available() -> bool:
    return (Path(__file__).with_name("search.so")).is_file() or shutil.which("cc") is not None


def check_encoder() -> None:
    """Load the search library before saving Photo mode or starting a preview."""
    from app.chroma import dbs

    try:
        dbs._library()
    except (OSError, RuntimeError, AttributeError, subprocess.SubprocessError) as exc:
        raise RuntimeError(COMPILER_HELP) from exc


def render_pixels(
    image: Image.Image, profile: Profile, options: dict[str, Any], *, vflip: bool
) -> bytes:
    from app.chroma import dbs
    from app.quantizer import _apply_exposure

    if options["exposure"] or options["contrast"] != 100 or options["saturation"] != 100:
        image = _apply_exposure(image.convert("RGB"), options["exposure"])
        image = ImageEnhance.Color(image).enhance(options["saturation"] / 100)
        image = ImageEnhance.Contrast(image).enhance(options["contrast"] / 100)
    return dbs.render(image, profile).pack(vflip=vflip)
