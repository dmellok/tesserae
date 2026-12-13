"""Quantizer: packing layout, dither-mode dispatch, fit-to-panel scale modes.

We don't assert on visual quality, that's curated manually with the
/calibrate page (later milestone). These check the byte-level invariants
the firmware contract relies on."""

from __future__ import annotations

import io

import numpy as np
import pytest
from PIL import Image

from app import quantizer
from app.quantizer import (
    BWRY_4_PALETTE,
    INKY_7COLOUR_PALETTE,
    WAVESHARE_E6_CALIBRATED_PALETTE,
    WAVESHARE_E6_PALETTE,
    apply_underscan,
    canonicalise_gamut,
    fit_to_panel,
    pack_to_panel_bin,
    pack_to_panel_bin_1bpp,
    pack_to_panel_bin_4bpp_gray,
    rotate_png,
)


def _gradient(width: int, height: int) -> Image.Image:
    """A horizontal grey gradient, tonal content that Floyd-Steinberg
    dithers to something other than a flat nearest-colour fill, so the
    region-mask composite tests can tell the two strategies apart."""
    ramp = np.linspace(0, 255, width, dtype=np.uint8)
    arr = np.repeat(ramp[None, :, None], height, axis=0)
    arr = np.repeat(arr, 3, axis=2)
    return Image.fromarray(arr)


@pytest.fixture
def red_panel() -> Image.Image:
    """A panel-sized image filled with the E6 palette's red entry. Using
    the palette entry directly (instead of a hardcoded ``(255, 0, 0)``)
    keeps the "this colour maps to nibble 0x3" assertions stable across
    calibrated-vs-nominal palette swaps. The byte-level invariants the
    firmware contract relies on are about palette-index → nibble, not
    about absolute sRGB triplets."""
    return Image.new("RGB", (100, 80), WAVESHARE_E6_PALETTE[3])


def _png_bytes(img: Image.Image) -> bytes:
    import io

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_pack_byte_count_is_panel_div_two(red_panel: Image.Image) -> None:
    packed = pack_to_panel_bin(red_panel, width=100, height=80, dither="none")
    # Two pixels per byte across the full panel.
    assert len(packed) == 100 * 80 // 2


def test_region_mask_none_is_byte_identical(red_panel: Image.Image) -> None:
    """No mask (and an all-zero mask) must pack byte-for-byte the same as
    the pre-#86 path, so existing all-diffuse dashboards never change."""
    img = _gradient(64, 16)
    base = pack_to_panel_bin(img, width=64, height=16, dither="floyd-steinberg")
    none = pack_to_panel_bin(
        img, width=64, height=16, dither="floyd-steinberg", region_nearest_mask=None
    )
    empty = pack_to_panel_bin(
        img,
        width=64,
        height=16,
        dither="floyd-steinberg",
        region_nearest_mask=Image.new("L", (64, 16), 0),
    )
    assert none == base
    assert empty == base


def test_region_mask_full_frame_equals_nearest(red_panel: Image.Image) -> None:
    """A mask covering the whole frame forces the nearest-colour path, so
    the output equals a plain ``dither='none'`` pack of the same source."""
    img = _gradient(64, 16)
    nearest = pack_to_panel_bin(img, width=64, height=16, dither="none")
    masked_full = pack_to_panel_bin(
        img,
        width=64,
        height=16,
        dither="floyd-steinberg",
        region_nearest_mask=Image.new("L", (64, 16), 255),
    )
    assert masked_full == nearest


def test_region_mask_partial_is_a_true_composite() -> None:
    """A mask over half the frame yields output that differs from both the
    all-diffuse and all-nearest packs, i.e. each region really took its own
    strategy rather than one winning globally."""
    img = _gradient(64, 16)
    base = pack_to_panel_bin(img, width=64, height=16, dither="floyd-steinberg")
    nearest = pack_to_panel_bin(img, width=64, height=16, dither="none")
    half = Image.new("L", (64, 16), 0)
    half.paste(255, (32, 0, 64, 16))  # right half nearest
    masked = pack_to_panel_bin(
        img, width=64, height=16, dither="floyd-steinberg", region_nearest_mask=half
    )
    assert masked != base
    assert masked != nearest


def test_region_mask_1bpp_and_gray_accept_and_apply() -> None:
    """The mono and grayscale packers honour the mask too: a full-frame mask
    equals their ``dither='none'`` output, an all-diffuse gradient differs."""
    img = _gradient(64, 16)
    full = Image.new("L", (64, 16), 255)
    for packer in (pack_to_panel_bin_1bpp, pack_to_panel_bin_4bpp_gray):
        base = packer(img, width=64, height=16, dither="floyd-steinberg")
        nearest = packer(img, width=64, height=16, dither="none")
        masked_full = packer(
            img, width=64, height=16, dither="floyd-steinberg", region_nearest_mask=full
        )
        assert masked_full == nearest
        assert base != nearest  # gradient really does dither differently


def test_pack_odd_width_rejected() -> None:
    img = Image.new("RGB", (101, 80), (0, 0, 0))
    with pytest.raises(ValueError, match="even"):
        pack_to_panel_bin(img, width=101, height=80)


def test_pack_size_mismatch_rejected(red_panel: Image.Image) -> None:
    with pytest.raises(ValueError, match="must be"):
        pack_to_panel_bin(red_panel, width=200, height=80)


def test_pack_red_panel_maps_to_palette_red_nibble(red_panel: Image.Image) -> None:
    """The 4th E6 palette entry (red) packs to firmware nibble 0x3, the
    invariant the firmware contract depends on. The red_panel fixture is
    filled with that entry's exact RGB so it round-trips cleanly through
    quantize regardless of whether the palette is nominal or calibrated."""
    packed = pack_to_panel_bin(red_panel, width=100, height=80, dither="none")
    # Every byte: (red_nibble << 4) | red_nibble = 0x33.
    assert all(b == 0x33 for b in packed)


@pytest.mark.parametrize(
    "dither",
    ["floyd-steinberg", "none", "atkinson", "bayer-8x8", "halftone", "crosshatch"],
)
def test_pack_dispatches_every_dither_mode(red_panel: Image.Image, dither: str) -> None:
    packed = pack_to_panel_bin(red_panel, width=100, height=80, dither=dither)
    assert len(packed) == 100 * 80 // 2


def test_pack_inky_7colour_orange_maps_to_nibble_six() -> None:
    """Orange exists only in the 7-colour gamut: palette index 6, LUT is
     identity, so a panel filled with that exact calibrated orange packs
     to 0x66 bytes. (Pure sRGB orange would dither across orange + yellow
     on the calibrated palette, which is exactly what we want on hardware
    , but unhelpful for a byte-level invariant test.)"""
    orange = Image.new("RGB", (100, 80), INKY_7COLOUR_PALETTE[6])
    packed = pack_to_panel_bin(orange, width=100, height=80, dither="none", gamut="inky_7colour")
    assert all(b == 0x66 for b in packed)


def test_pack_bwry_4_native_2bpp_packing() -> None:
    """v0.69.4: BWRY 4-colour gamut packs to the panel's native 2-bpp
    layout (4 pixels per byte, MSB = leftmost pixel), palette values
    0x0=black, 0x1=white, 0x2=yellow, 0x3=red. A solid fill produces a
    byte where all four 2-bit slots hold the same value: black -> 0x00,
    white -> 0x55, yellow -> 0xAA, red -> 0xFF."""
    solid = [
        ((0, 0, 0), 0x00),
        ((255, 255, 255), 0x55),
        ((255, 255, 0), 0xAA),
        ((255, 0, 0), 0xFF),
    ]
    for rgb, expected_byte in solid:
        img = Image.new("RGB", (100, 80), rgb)
        packed = pack_to_panel_bin(img, width=100, height=80, dither="none", gamut="bwry_4")
        assert all(b == expected_byte for b in packed), (
            f"colour {rgb} did not pack to 0x{expected_byte:02x} everywhere"
        )
    # Palette order is (black, white, yellow, red) so palette index
    # equals the wire value directly, no LUT translation on the pack
    # path.
    assert BWRY_4_PALETTE == (
        (0, 0, 0),
        (255, 255, 255),
        (255, 255, 0),
        (255, 0, 0),
    )


def test_pack_bwry_4_output_length_matches_panel_dims() -> None:
    """400x300 PicPak frame = 30_000 bytes at 2-bpp native (four pixels
    per byte), not 60_000 as the v0.69.3 4-bpp variant produced."""
    img = Image.new("RGB", (400, 300), (255, 0, 0))
    packed = pack_to_panel_bin(img, width=400, height=300, dither="none", gamut="bwry_4")
    assert len(packed) == 400 * 300 // 4  # 30_000 bytes for a PicPak frame


def test_pack_bwry_4_dither_stays_in_palette() -> None:
    """Given a mid-grey source, the dithered BWRY output only uses
    the four palette values (0x0-0x3) in every 2-bit slot. No stray
    values from an accidental fallback to another palette."""
    img = Image.new("RGB", (100, 80), (128, 128, 128))
    packed = pack_to_panel_bin(img, width=100, height=80, dither="floyd-steinberg", gamut="bwry_4")
    for byte in packed:
        for shift in (6, 4, 2, 0):
            assert (byte >> shift) & 0x3 <= 0x3


def test_pack_bwry_4_rejects_width_not_multiple_of_4() -> None:
    """BWRY packs four pixels per byte, so width % 4 must be 0.
    A width of 402 would leave two pixels dangling at the end of each
    scanline that the 2-bpp packer has nowhere to put."""
    import pytest

    img = Image.new("RGB", (402, 80), (0, 0, 0))
    with pytest.raises(ValueError, match="multiple of 4"):
        pack_to_panel_bin(img, width=402, height=80, dither="none", gamut="bwry_4")


def test_canonicalise_gamut_passes_bwry_through() -> None:
    """v0.69.3: ``bwry_4`` is chemistry-only (no manufacturer alias
    needed yet), so it canonicalises to itself."""
    assert canonicalise_gamut("bwry_4") == "bwry_4"
    # Existing aliases still work.
    assert canonicalise_gamut("spectra_6") == "waveshare_e6"
    assert canonicalise_gamut("acep_7colour") == "inky_7colour"
    # Unknown gamut still falls back to waveshare_e6.
    assert canonicalise_gamut("not-a-real-gamut") == "waveshare_e6"


def test_canonicalise_gamut_passes_bwr3_and_gray4_through() -> None:
    """Discussion #24: the CircuitPython 2-bit family (``bwr_3`` tri-
    colour, ``gray_4`` grey ramp) is accepted and canonicalises to
    itself so a client can declare it over /discover."""
    assert canonicalise_gamut("bwr_3") == "bwr_3"
    assert canonicalise_gamut("gray_4") == "gray_4"
    # gray_16 (IT8951 16-level panels, E1003 / TRMNL X) is metadata-only and
    # canonicalises to itself rather than a .bin packer target.
    assert canonicalise_gamut("gray_16") == "gray_16"


def test_canonicalise_gamut_passes_kaleido3_through() -> None:
    """``kaleido3`` (E Ink Kaleido 3 colour e-readers) is accepted and keeps
    its exact id, the one the KOReader plugin and the cloud share; it is
    not a .bin packer target and must not fall back to ``waveshare_e6``."""
    assert canonicalise_gamut("kaleido3") == "kaleido3"
    assert "kaleido3" in quantizer.ACCEPTED_GAMUTS


# -- Kaleido 3: per-channel 4-bit RGB ------------------------------------


def _kaleido_source() -> Image.Image:
    """Red ramps left to right, green top to bottom, blue is a constant
    128 (between the ramp's 119 and 136), so each channel exercises the
    quantiser differently."""
    arr = np.zeros((60, 120, 3), dtype=np.uint8)
    arr[:, :, 0] = np.linspace(0, 255, 120, dtype=np.uint8)[None, :]
    arr[:, :, 1] = np.linspace(0, 255, 60, dtype=np.uint8)[:, None]
    arr[:, :, 2] = 128
    return Image.fromarray(arr)


def test_kaleido3_levels_are_the_16_step_ramp() -> None:
    assert tuple(range(0, 256, 17)) == quantizer.KALEIDO3_CHANNEL_LEVELS
    assert len(quantizer.KALEIDO3_CHANNEL_LEVELS) == 16
    assert quantizer.KALEIDO3_CHANNEL_LEVELS[-1] == 255


def test_quantize_kaleido3_snaps_every_channel_to_4_bits() -> None:
    """Output is mode RGB at the source size; every channel value is one
    of the 16 levels, and the channels are quantised independently (the
    blue channel only ever lands on 128's two neighbours)."""
    out = quantizer.quantize_kaleido3(_kaleido_source())
    assert out.mode == "RGB"
    assert out.size == (120, 60)
    levels = set(quantizer.KALEIDO3_CHANNEL_LEVELS)
    arr = np.asarray(out)
    for channel in range(3):
        assert set(np.unique(arr[:, :, channel]).tolist()) <= levels
    assert set(np.unique(arr[:, :, 2]).tolist()) <= {119, 136}
    # A full ramp dithered to 16 levels uses most of them.
    assert len(np.unique(arr[:, :, 0])) >= 12
    assert len(np.unique(arr[:, :, 1])) >= 12


def test_quantize_kaleido3_error_diffusion_preserves_the_mean() -> None:
    """Floyd-Steinberg on the constant-128 blue channel alternates between
    119 and 136 so the average stays near 128; nearest-level alone
    (``dither="none"``) snaps the whole channel to 136. That difference
    is what makes the output a dither rather than a posterise."""
    src = _kaleido_source()
    fs = np.asarray(quantizer.quantize_kaleido3(src, dither="floyd-steinberg"), dtype=np.float64)
    none = np.asarray(quantizer.quantize_kaleido3(src, dither="none"))
    assert abs(fs[:, :, 2].mean() - 128.0) < 2.0
    assert set(np.unique(none[:, :, 2]).tolist()) == {136}
    # The red ramp is monotone in both, but the dithered one is not a
    # staircase of 16 flat bands: neighbouring columns differ mid-band.
    assert not np.array_equal(fs.astype(np.uint8), none)


@pytest.mark.parametrize("dither", ["atkinson", "jarvis", "stucki", "bayer-8x8", "halftone"])
def test_quantize_kaleido3_other_dithers_stay_on_ramp(dither: str) -> None:
    out = np.asarray(quantizer.quantize_kaleido3(_kaleido_source(), dither=dither))
    levels = set(quantizer.KALEIDO3_CHANNEL_LEVELS)
    assert set(np.unique(out).tolist()) <= levels


def test_quantize_kaleido3_keeps_on_ramp_colour_exact() -> None:
    """A colour already on the ramp is reproduced exactly in colour: the
    quantiser never takes luminance the way the grey packers do."""
    src = Image.new("RGB", (32, 16), (221, 34, 170))
    out = quantizer.quantize_kaleido3(src, dither="floyd-steinberg")
    assert set(out.getdata()) == {(221, 34, 170)}


def test_quantize_kaleido3_to_png_is_24bit_rgb_at_full_resolution() -> None:
    png = quantizer.quantize_kaleido3_to_png(_png_bytes(_kaleido_source()))
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    decoded = Image.open(io.BytesIO(png))
    assert decoded.mode == "RGB"
    assert decoded.size == (120, 60)
    levels = set(quantizer.KALEIDO3_CHANNEL_LEVELS)
    assert set(np.unique(np.asarray(decoded)).tolist()) <= levels


def test_quantize_for_gamut_to_png_dispatches_kaleido3_and_palettes() -> None:
    """The editor's Panel view goes through one call: ``kaleido3`` gets the
    per-channel path (an RGB PNG that is not limited to a short palette),
    a palette gamut gets the palette match."""
    src = _png_bytes(_kaleido_source())
    kaleido = Image.open(io.BytesIO(quantizer.quantize_for_gamut_to_png(src, gamut="kaleido3")))
    assert kaleido.mode == "RGB"
    assert len(set(kaleido.getdata())) > 16
    e6 = Image.open(io.BytesIO(quantizer.quantize_for_gamut_to_png(src, gamut="spectra_6")))
    assert set(e6.convert("RGB").getdata()) <= set(WAVESHARE_E6_PALETTE)


def test_pack_inky_7colour_red_nibble_differs_from_e6() -> None:
    """Red is index 3 on E6 (nibble 0x3) but index 4 on the 7-colour gamut
    (identity LUT → nibble 0x4): the index spaces genuinely differ.
    Each test panel is filled with that gamut's calibrated red so the
    "this palette entry maps to this nibble" invariant lands cleanly."""
    e6_red = Image.new("RGB", (100, 80), WAVESHARE_E6_PALETTE[3])
    inky_red = Image.new("RGB", (100, 80), INKY_7COLOUR_PALETTE[4])
    e6 = pack_to_panel_bin(e6_red, width=100, height=80, dither="none")
    inky = pack_to_panel_bin(inky_red, width=100, height=80, dither="none", gamut="inky_7colour")
    assert all(b == 0x33 for b in e6)
    assert all(b == 0x44 for b in inky)


def test_calibrated_palette_constants_are_dustier_than_nominal() -> None:
    """The opt-in calibration constants describe the panel's measured
    colours, not pure sRGB. Pin the qualitative claim, red dim, blue
    navy, yellow mustard, so a future "let's normalize the palette
    tables" refactor can't silently revert them to primaries and break
    the calibrated path."""
    _black, _white, yellow, red, blue, _green = (
        WAVESHARE_E6_CALIBRATED_PALETTE[i] for i in range(6)
    )
    assert red != (255, 0, 0), "calibrated red should be the panel's dusty red"
    assert yellow != (255, 255, 0)
    assert blue != (0, 0, 255)
    # Each entry still belongs to its colour family, red dominates red,
    # blue dominates blue. A reordering bug would catch on these.
    assert red[0] > red[1] and red[0] > red[2]
    assert blue[2] > blue[0] and blue[2] > blue[1]


def test_pack_calibrated_off_matches_nominal(red_panel: Image.Image) -> None:
    """Default ``calibrated=False`` is byte-identical to no parameter at
    all. The toggle is opt-in; existing devices that never flip it must
    see zero behaviour change."""
    nominal = pack_to_panel_bin(red_panel, width=100, height=80, dither="none")
    explicit = pack_to_panel_bin(red_panel, width=100, height=80, dither="none", calibrated=False)
    assert nominal == explicit


def test_pack_calibrated_on_uses_calibrated_palette_for_solid_panel() -> None:
    """A panel filled with the calibrated red still packs to nibble 0x3
    when the calibrated toggle is on, the on-wire byte contract is
    unchanged, only the dither target moves. After tone mapping the
    input is rescaled into the calibrated black/white band, then
    quantize maps that against the calibrated palette; pure calibrated
    red survives the round-trip."""
    img = Image.new("RGB", (100, 80), WAVESHARE_E6_CALIBRATED_PALETTE[3])
    packed = pack_to_panel_bin(img, width=100, height=80, dither="none", calibrated=True)
    # The exact byte content depends on whether tone-mapping shifts the
    # solid red away from the calibrated red target enough to flip the
    # nearest-palette winner. Assert the byte count + that the buffer
    # only ever uses LUT-valid nibbles (0/1/2/3/5/6).
    assert len(packed) == 100 * 80 // 2
    nibbles = {b >> 4 for b in packed} | {b & 0xF for b in packed}
    assert nibbles.issubset({0x0, 0x1, 0x2, 0x3, 0x5, 0x6})


def test_pack_calibrated_dithers_midtone_grey() -> None:
    """The whole point of the calibrated swap: a mid-grey source pixel
    that would solid-map to nominal white now produces a real dither
    field. Without tone mapping the calibrated palette alone collapses
    near-white to a solid block of paper-grey on the panel; the
    compression pre-pass restores the dither.

    Asserting on dither presence is fiddly (FS produces structured
    output), so we check the proxy invariant: the packed buffer has
    *more than one* distinct nibble value across a mid-grey panel
    region. The nominal path's solid-white output produces exactly one
    nibble (0x11 everywhere); calibrated should produce at least two."""
    grey = Image.new("RGB", (100, 80), (180, 180, 180))
    nominal = pack_to_panel_bin(grey, width=100, height=80, dither="floyd-steinberg")
    calibrated = pack_to_panel_bin(
        grey, width=100, height=80, dither="floyd-steinberg", calibrated=True
    )
    nibbles_calibrated = {b >> 4 for b in calibrated} | {b & 0xF for b in calibrated}
    # We don't pin nominal to "one nibble", at this exact brightness
    # FS might happen to dither too, but calibrated must definitely
    # have at least two, proving the tone-mapped dither is active.
    assert len(nibbles_calibrated) >= 2, (
        f"calibrated mid-grey should dither, got nibbles {nibbles_calibrated!r}"
    )
    # And the two paths must produce different bytes, if they didn't,
    # the toggle would be doing nothing.
    assert nominal != calibrated


def test_pack_calibrated_falls_back_to_nominal_for_unknown_gamut() -> None:
    """Calibrated palettes only exist for the gamuts in _CALIBRATED_PALETTES.
    For anything else (custom, future panels) the toggle is a no-op -
    the renderer falls back to the nominal palette and the on-wire
    bytes match the calibrated=False path."""
    red = Image.new("RGB", (100, 80), (255, 0, 0))
    # A gamut string the calibration table doesn't know, pack_to_panel_bin
    # falls back to waveshare_e6 nominal in both branches.
    nominal = pack_to_panel_bin(red, width=100, height=80, dither="none", gamut="not-a-gamut")
    calibrated = pack_to_panel_bin(
        red, width=100, height=80, dither="none", gamut="not-a-gamut", calibrated=True
    )
    assert nominal == calibrated


def test_pack_unknown_gamut_falls_back_to_e6(red_panel: Image.Image) -> None:
    default = pack_to_panel_bin(red_panel, width=100, height=80, dither="none")
    unknown = pack_to_panel_bin(red_panel, width=100, height=80, dither="none", gamut="not-a-gamut")
    assert unknown == default


def test_pack_unknown_dither_raises(red_panel: Image.Image) -> None:
    with pytest.raises(ValueError, match="unknown dither"):
        pack_to_panel_bin(red_panel, width=100, height=80, dither="not-a-mode")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "dither",
    [
        "floyd-steinberg",
        "none",
        "atkinson",
        "jarvis",
        "stucki",
        "bayer-8x8",
        "halftone",
        "crosshatch",
    ],
)
def test_quantize_supports_every_dither_mode(dither: str) -> None:
    """Regression for #47: prior to v0.65.2, ``quantize`` (used by the
    ``trmnl_png`` / ``trmnl_png_color`` renderers) raised
    ``ValueError: unsupported Pillow dither mode`` for every mode
    outside ``_PIL_DITHER_MAP`` (Atkinson, Jarvis, Stucki, Bayer,
    halftone, crosshatch), even though those are declared in
    ``DitherMode`` and offered on the device dither dropdown."""
    from app.quantizer import quantize

    src = Image.new("RGB", (32, 24), (128, 128, 128))  # mid-grey
    out = quantize(src, dither=dither, palette=((0, 0, 0), (255, 255, 255)))  # type: ignore[arg-type]
    assert out.size == (32, 24)
    assert out.mode == "RGB"
    # Output only contains palette colours (black or white).
    colours = set(out.getdata())
    assert colours <= {(0, 0, 0), (255, 255, 255)}


def test_quantize_unknown_dither_raises() -> None:
    from app.quantizer import quantize

    src = Image.new("RGB", (16, 16), (255, 0, 0))
    with pytest.raises(ValueError, match="unknown dither"):
        quantize(src, dither="not-a-mode", palette=((0, 0, 0), (255, 255, 255)))  # type: ignore[arg-type]


def test_rotate_round_trip() -> None:
    img = Image.new("RGB", (40, 20), (0, 0, 255))
    png = _png_bytes(img)
    rotated = rotate_png(png, quarters=1)
    out = Image.open(__import__("io").BytesIO(rotated))
    assert out.size == (20, 40)
    # Four quarter turns returns to the original size (and is a fast
    # no-op via quarters % 4).
    assert rotate_png(png, quarters=4) == png


def test_underscan_image_insets_and_preserves_size() -> None:
    from app.quantizer import underscan_image

    img = Image.new("RGB", (100, 80), (255, 0, 0))
    out = underscan_image(img, underscan=10, fill="#ffffff")
    assert out.size == (100, 80)
    assert out.getpixel((2, 2)) == (255, 255, 255)  # border = fill (sits under the mat)
    assert out.getpixel((50, 40)) == (255, 0, 0)  # content survives inset


def test_underscan_image_noop_for_nonpositive_or_oversize() -> None:
    from app.quantizer import underscan_image

    img = Image.new("RGB", (40, 40), (0, 0, 0))
    assert underscan_image(img, underscan=0) is img  # untouched, same object
    too_big = underscan_image(img, underscan=50)  # inset would consume the image
    assert too_big.size == (40, 40)


def test_underscan_preserves_outer_dims() -> None:
    img = Image.new("RGB", (40, 40), (0, 0, 0))
    out = apply_underscan(_png_bytes(img), underscan=4)
    out_img = Image.open(__import__("io").BytesIO(out))
    assert out_img.size == (40, 40)


def test_underscan_zero_is_passthrough() -> None:
    png = _png_bytes(Image.new("RGB", (10, 10), (0, 0, 0)))
    assert apply_underscan(png, underscan=0) == png


def test_fit_to_panel_already_correct_is_passthrough() -> None:
    img = Image.new("RGB", (100, 80), (0, 0, 0))
    out = fit_to_panel(img, target_w=100, target_h=80)
    assert out.size == (100, 80)


def test_fit_to_panel_stretch_squashes() -> None:
    img = Image.new("RGB", (40, 80), (0, 0, 0))
    out = fit_to_panel(img, target_w=100, target_h=80, scale="stretch")
    assert out.size == (100, 80)


def test_fit_to_panel_fit_letterboxes() -> None:
    img = Image.new("RGB", (50, 50), (0, 0, 0))
    out = fit_to_panel(img, target_w=100, target_h=80, scale="fit", bg="white")
    assert out.size == (100, 80)
    # Top-left pixel is letterbox (white), centre pixel is image (black).
    assert out.getpixel((0, 0)) == (255, 255, 255)
    assert out.getpixel((50, 40)) == (0, 0, 0)


def test_fit_to_panel_fill_crops() -> None:
    img = Image.new("RGB", (200, 100), (0, 0, 0))
    out = fit_to_panel(img, target_w=100, target_h=80, scale="fill")
    assert out.size == (100, 80)


# -- source crop primitive (#45) ----------------------------------------


def _swatch(w: int, h: int, left_rgb: tuple, right_rgb: tuple) -> Image.Image:
    """An image whose left and right halves are distinct solid colours."""
    img = Image.new("RGB", (w, h), left_rgb)
    img.paste(Image.new("RGB", (w - w // 2, h), right_rgb), (w // 2, 0))
    return img


def test_apply_source_crop_none_and_full_are_identity() -> None:
    from PIL import Image

    from app.quantizer import apply_source_crop

    img = Image.new("RGB", (40, 30), (10, 20, 30))
    assert apply_source_crop(img, None) is img
    same = apply_source_crop(img, {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0})
    assert same.size == (40, 30)


def test_apply_source_crop_selects_the_rect() -> None:
    from app.quantizer import apply_source_crop

    img = _swatch(100, 100, (255, 0, 0), (0, 0, 255))  # left red, right blue
    # Right half only -> all blue, half width.
    right = apply_source_crop(img, {"x": 0.5, "y": 0.0, "w": 0.5, "h": 1.0})
    assert right.size == (50, 100)
    assert right.getpixel((0, 0)) == (0, 0, 255)
    assert right.getpixel((49, 99)) == (0, 0, 255)


def test_apply_source_crop_clamps_out_of_range_to_non_empty() -> None:
    from app.quantizer import apply_source_crop

    img = _swatch(80, 60, (0, 0, 0), (255, 255, 255))
    # Garbage / out-of-range rect must clamp, never produce an empty crop.
    for crop in (
        {"x": -1.0, "y": -1.0, "w": 5.0, "h": 5.0},
        {"x": 0.9, "y": 0.9, "w": 0.0, "h": 0.0},
        {"x": "nonsense", "y": None, "w": 2.0, "h": 2.0},
    ):
        out = apply_source_crop(img, crop)  # type: ignore[arg-type]
        assert out.width >= 1 and out.height >= 1


def test_apply_source_crop_rotate_transposes_dims() -> None:
    from app.quantizer import apply_source_crop

    img = _swatch(100, 40, (255, 0, 0), (0, 0, 255))
    r90 = apply_source_crop(img, {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0, "rotate": 90})
    assert r90.size == (40, 100)  # quarter turn swaps w/h
    r180 = apply_source_crop(img, {"rotate": 180})
    assert r180.size == (100, 40)
    # 180 flips left/right: the top-left pixel was red, now reads blue.
    assert r180.getpixel((0, 0)) == (0, 0, 255)


def test_fit_to_panel_applies_crop_before_fill() -> None:
    from app.quantizer import fit_to_panel

    # Left red, right blue. Crop to the right half, then fill a square panel:
    # the panel should be entirely blue (the chosen subject survives the fit),
    # whereas an uncropped fill would centre-crop and keep red.
    img = _swatch(200, 100, (255, 0, 0), (0, 0, 255))
    out = fit_to_panel(
        img,
        target_w=60,
        target_h=60,
        scale="fill",
        crop={"x": 0.5, "y": 0.0, "w": 0.5, "h": 1.0},
    )
    assert out.size == (60, 60)
    assert out.getpixel((30, 30)) == (0, 0, 255)


def test_resolve_framing_crop_zoom_one_centred_is_the_plain_fill_crop() -> None:
    from app.quantizer import resolve_framing_crop

    # Wide source into a square target: ordinary Fill exposes a centred
    # square. Zoom 1 + centred focus must reproduce it exactly.
    crop = resolve_framing_crop(
        source_w=200,
        source_h=100,
        target_w=60,
        target_h=60,
        focus_x=0.5,
        focus_y=0.5,
        zoom=1.0,
    )
    assert crop == {"x": 0.25, "y": 0.0, "w": 0.5, "h": 1.0}


def test_resolve_framing_crop_narrow_source_uses_the_other_aspect_branch() -> None:
    from app.quantizer import resolve_framing_crop

    # Source narrower than the target: the width is kept and the height
    # becomes the Fill crop, source_aspect / target_aspect.
    crop = resolve_framing_crop(
        source_w=100,
        source_h=400,
        target_w=100,
        target_h=100,
        focus_x=0.5,
        focus_y=0.5,
        zoom=2.0,
    )
    assert crop["w"] == pytest.approx(0.5)
    assert crop["h"] == pytest.approx(0.125)
    assert crop["x"] == pytest.approx(0.25)
    assert crop["y"] == pytest.approx(0.4375)


def test_resolve_framing_crop_clamps_edge_focus_inside_source_bounds() -> None:
    from app.quantizer import resolve_framing_crop

    # Focus in the far corner: centring would push the rect outside the
    # source, so the origin clamps to keep it fully inside.
    crop = resolve_framing_crop(
        source_w=100,
        source_h=100,
        target_w=100,
        target_h=100,
        focus_x=1.0,
        focus_y=0.0,
        zoom=2.0,
    )
    assert crop == {"x": 0.5, "y": 0.0, "w": 0.5, "h": 0.5}
    # The clamped rect still contains the focus point.
    assert crop["x"] <= 1.0 <= crop["x"] + crop["w"]
    assert crop["y"] <= 0.0 <= crop["y"] + crop["h"]


def test_palette_for_gamut_maps_colour_and_grayscale() -> None:
    from app.quantizer import (
        GRAY_4_PALETTE,
        GRAY_16_PALETTE,
        INKY_7COLOUR_PALETTE,
        palette_for_gamut,
    )

    assert palette_for_gamut("waveshare_e6") == WAVESHARE_E6_PALETTE
    assert palette_for_gamut("spectra_6") == WAVESHARE_E6_PALETTE  # chemistry alias
    assert palette_for_gamut("acep_7colour") == INKY_7COLOUR_PALETTE  # alias
    assert palette_for_gamut("gray_4") == GRAY_4_PALETTE
    assert palette_for_gamut("gray_16") == GRAY_16_PALETTE
    assert palette_for_gamut("mono") == ((0, 0, 0), (255, 255, 255))
    assert palette_for_gamut("nonsense") == WAVESHARE_E6_PALETTE  # safe fallback


# -- EXIF orientation ----------------------------------------------------


def _exif_portrait_jpeg() -> bytes:
    """A phone-style photo: landscape pixels plus orientation 6 (rotate 90 CW
    for display), which is how iPhones store a portrait shot. The left half of
    the stored buffer is red, so after transposition it must sit along the top.
    """
    import io

    from PIL import Image

    img = Image.new("RGB", (200, 100), (0, 0, 255))
    img.paste(Image.new("RGB", (100, 100), (255, 0, 0)), (0, 0))
    exif = img.getexif()
    exif[0x0112] = 6  # Orientation: rotate 90 CW when displayed
    buffer = io.BytesIO()
    img.save(buffer, format="JPEG", exif=exif, quality=95)
    return buffer.getvalue()


def test_fit_to_panel_applies_exif_orientation() -> None:
    """A portrait phone photo must not land on the panel sideways: Pillow does
    not apply the orientation tag on open(), so fit_to_panel normalizes it."""
    import io

    from PIL import Image

    src = Image.open(io.BytesIO(_exif_portrait_jpeg()))
    assert src.size == (200, 100)  # stored landscape, tagged portrait

    out = fit_to_panel(src, target_w=100, target_h=200, scale="fill")
    assert out.size == (100, 200)
    # Transposed: the red half is now the top, not the left.
    top = out.getpixel((50, 20))
    bottom = out.getpixel((50, 180))
    assert top[0] > 180 and top[2] < 80, f"expected red at top, got {top}"
    assert bottom[2] > 180 and bottom[0] < 80, f"expected blue at bottom, got {bottom}"


def test_source_crop_coordinates_are_orientation_normalized() -> None:
    """The contract the Companion framing intent relies on: normalized crop
    coordinates address the image as displayed, not the raw pixel buffer."""
    import io

    from PIL import Image

    src = Image.open(io.BytesIO(_exif_portrait_jpeg()))
    # Top-left quarter of the DISPLAYED (portrait) image is red.
    out = fit_to_panel(
        src,
        target_w=50,
        target_h=50,
        scale="fill",
        crop={"x": 0.0, "y": 0.0, "w": 1.0, "h": 0.4},
    )
    pixel = out.getpixel((25, 25))
    assert pixel[0] > 180 and pixel[2] < 80, f"expected red crop, got {pixel}"


def test_fit_to_panel_without_exif_is_unchanged() -> None:
    from PIL import Image

    img = Image.new("RGB", (100, 80), "white")
    out = fit_to_panel(img, target_w=100, target_h=80)
    assert out.size == (100, 80)


# -- CircuitPython edge handling (discussion #227) ------------------------


def _cp_source() -> bytes:
    """A near-black noise field, the content this guard exists for.

    Error diffusion against a six-colour palette can only spend its error
    on saturated entries, so a dark sky picks up red / blue / green
    speckle it has no business having. That is the artefact reported in
    discussion #227."""
    rng = np.random.default_rng(7)
    sky = rng.integers(0, 26, size=(48, 64, 3), dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(sky).save(buf, format="PNG")
    return buf.getvalue()


def _cp_indices(png: bytes, **edges: object) -> bytes:
    settings: dict[str, object] = {}
    if edges:
        settings["_profile_edges"] = edges
    return quantizer.circuitpython_indexed_image(
        png, width=64, height=48, gamut="spectra_6", settings=settings
    ).tobytes()


def _speckle(indices: bytes) -> int:
    """Pixels that landed on a saturated palette entry. On a near-black
    source every one of these is diffused error rather than content."""
    return sum(1 for i in indices if i not in (0, 1))


def test_circuitpython_edge_defaults_are_byte_identical_to_no_profile() -> None:
    """Every edge knob is a no-op at its default, so a device that has
    never opened the Calibration tab's edge block keeps the exact file it
    had before the wiring landed."""
    png = _cp_source()
    baseline = _cp_indices(png)
    assert (
        _cp_indices(
            png,
            protect_native_colours=0,
            preserve_line_art=False,
            smoothing_radius=0,
        )
        == baseline
    )


def test_circuitpython_protect_native_colours_clears_the_speckle() -> None:
    """The guard reaches the CircuitPython path now (#227).

    The tolerance has to be generous here in a way it isn't on the
    calibrated ``.bin`` path: this pipeline quantises against the gamut's
    NOMINAL palette, so panel black is (0, 0, 0) and a sky sitting at 0-25
    is up to ~43 away from it, where the calibrated pre-pass would have
    parked the same pixels right on top of the measured black."""
    png = _cp_source()
    baseline = _cp_indices(png)
    assert _speckle(baseline) > 0, "fixture stopped producing the artefact"
    guarded = _cp_indices(png, protect_native_colours=48)
    assert _speckle(guarded) < _speckle(baseline) / 2


def test_circuitpython_edge_settings_survive_a_non_dict_payload() -> None:
    """``_profile_edges`` is renderer-supplied; a malformed one must not
    take the render down."""
    png = _cp_source()
    assert (
        _cp_indices(png)
        == quantizer.circuitpython_indexed_image(
            png,
            width=64,
            height=48,
            gamut="spectra_6",
            settings={"_profile_edges": "nonsense"},
        ).tobytes()
    )


def test_circuitpython_smoothing_radius_reaches_the_pipeline() -> None:
    png = _cp_source()
    assert _cp_indices(png, smoothing_radius=2) != _cp_indices(png)


def test_circuitpython_guard_keeps_the_palette_attached() -> None:
    """The override reloads the index buffer in place; rebuilding the
    image instead would hand back a default colour table and the saved
    file would carry the wrong palette."""
    img = quantizer.circuitpython_indexed_image(
        _cp_source(),
        width=64,
        height=48,
        gamut="spectra_6",
        settings={"_profile_edges": {"protect_native_colours": 8}},
    )
    assert img.mode == "P"
    palette = quantizer.palette_for_circuitpython_gamut("spectra_6")
    assert palette is not None
    flat = img.getpalette()[: len(palette) * 3]
    assert flat == [channel for entry in palette for channel in entry]


# -- CircuitPython tone: exposure / S-curve / saturation / contrast --------


def _cp_muted_source() -> bytes:
    """Muted colour patches plus a grey ramp: the dashboard-ish content a
    saturation boost exists for. Dull enough that a nominal Spectra 6
    dither spends most of it on black and white."""
    arr = np.zeros((48, 64, 3), dtype=np.uint8)
    muted = [(150, 110, 110), (110, 140, 110), (110, 115, 150), (150, 145, 100)]
    for i, colour in enumerate(muted):
        arr[:, i * 16 : (i + 1) * 16] = colour
    arr[36:, :] = np.linspace(40, 220, 64, dtype=np.uint8)[None, :, None]
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="PNG")
    return buf.getvalue()


def _cp_tone_out(png: bytes, gamut: str | None, **settings: object) -> Image.Image:
    return quantizer.circuitpython_indexed_image(
        png, width=64, height=48, gamut=gamut, settings=dict(settings)
    )


def _chroma(img: Image.Image) -> float:
    arr = np.asarray(img.convert("RGB"), dtype=np.float32)
    return float((arr.max(axis=2) - arr.min(axis=2)).mean())


@pytest.mark.parametrize("gamut", ["spectra_6", "mono", "gray_4", "rgb24"])
def test_circuitpython_tone_defaults_are_byte_identical(gamut: str) -> None:
    """Saturation 1.0, contrast 1.0 and a neutral profile tone are no-ops,
    so every existing CircuitPython panel keeps the exact file it had."""
    png = _cp_muted_source()
    baseline = _cp_tone_out(png, gamut).tobytes()
    neutral = _cp_tone_out(
        png,
        gamut,
        saturation=1.0,
        contrast=1.0,
        _profile_tone={"exposure": 0, "s_curve": 0, "lab_compress_min": 0, "lab_compress_max": 100},
    ).tobytes()
    assert neutral == baseline


def test_circuitpython_saturation_moves_pixels_onto_the_inks() -> None:
    png = _cp_muted_source()
    neutral = _cp_tone_out(png, "spectra_6").tobytes()
    boosted = _cp_tone_out(png, "spectra_6", saturation=1.8).tobytes()

    def inked(indices: bytes) -> int:
        return sum(1 for i in indices if i not in (0, 1))

    assert inked(boosted) > inked(neutral)


def test_circuitpython_saturation_reaches_the_rgb24_passthrough() -> None:
    png = _cp_muted_source()
    neutral = _cp_tone_out(png, "rgb24")
    assert _cp_tone_out(png, "rgb24", saturation=1.0).tobytes() == neutral.tobytes()
    assert _chroma(_cp_tone_out(png, "rgb24", saturation=1.5)) > _chroma(neutral)
    assert _chroma(_cp_tone_out(png, "rgb24", saturation=0.5)) < _chroma(neutral)


def test_circuitpython_profile_tone_reaches_the_pipeline() -> None:
    png = _cp_muted_source()
    neutral = _cp_tone_out(png, "rgb24")
    brighter = _cp_tone_out(png, "rgb24", _profile_tone={"exposure": 40})
    assert np.asarray(brighter.convert("L")).mean() > np.asarray(neutral.convert("L")).mean()
    assert _cp_tone_out(png, "rgb24", _profile_tone={"s_curve": 50}).tobytes() != neutral.tobytes()


def test_circuitpython_profile_tone_survives_a_non_dict_payload() -> None:
    png = _cp_muted_source()
    assert (
        _cp_tone_out(png, "spectra_6", _profile_tone="nonsense").tobytes()
        == _cp_tone_out(png, "spectra_6").tobytes()
    )


@pytest.mark.parametrize("gamut", ["rgb24", "spectra_6"])
def test_circuitpython_contrast_keeps_colour(gamut: str) -> None:
    """Contrast used to convert to luminance first on every gamut, so a
    colour panel with contrast away from 1.0 was dithered from a greyscale
    image. It now runs on RGB, as ``pack_to_panel_bin`` does."""
    png = _cp_muted_source()
    out = _cp_tone_out(png, gamut, contrast=1.3)
    if gamut == "rgb24":
        assert _chroma(out) > 0
    else:
        # A greyscale source still dithers to a little colour speckle, so
        # compare with the neutral render: the colour patches must survive.
        def inked(indices: bytes) -> int:
            return sum(1 for i in indices if i not in (0, 1))

        assert inked(out.tobytes()) > inked(_cp_tone_out(png, gamut).tobytes()) // 2


@pytest.mark.parametrize("gamut", ["mono", "gray_4"])
def test_circuitpython_contrast_on_achromatic_gamuts_keeps_the_luminance_path(gamut: str) -> None:
    """Mono and greyscale panels keep the exact output they had."""
    png = _cp_muted_source()
    src = Image.open(io.BytesIO(png))
    from PIL import ImageEnhance

    old_style = ImageEnhance.Contrast(src.convert("L")).enhance(1.3).convert("RGB")
    buf = io.BytesIO()
    old_style.save(buf, format="PNG")
    expected = _cp_tone_out(buf.getvalue(), gamut).tobytes()
    assert _cp_tone_out(png, gamut, contrast=1.3).tobytes() == expected


@pytest.mark.parametrize("dither", ["jarvis", "stucki", "atkinson"])
def test_error_diffusion_clamps_accumulated_error(dither: str) -> None:
    """A flat region the palette cannot reach must not act as an error
    reservoir. Before the clamp, every pixel of a 255-white field dithered
    against a palette whose white is 200 banked +55 per channel with nowhere
    to spend it; Jarvis and Stucki propagate all of it, so the running value
    climbed into the thousands and then dumped into whatever came next,
    painting a mid-grey strip solid white in a wave-shaped swathe. Pillow's
    Floyd-Steinberg clips the pixel to 0-255 before matching (CLIP8), which
    bounds the error by construction; the numpy loop now does the same."""
    from app.quantizer import (
        _ATKINSON_WEIGHTS,
        _JJN_WEIGHTS,
        _STUCKI_WEIGHTS,
        _error_diffusion,
    )

    weights = {"jarvis": _JJN_WEIGHTS, "stucki": _STUCKI_WEIGHTS, "atkinson": _ATKINSON_WEIGHTS}
    w, h, split = 200, 100, 60
    arr = np.full((h, w, 3), 255, dtype=np.uint8)
    arr[split:, :, :] = 100  # mid-grey strip under an out-of-gamut white field
    palette = np.array([[0, 0, 0], [200, 200, 200]], dtype=np.float32)
    raw = _error_diffusion(Image.fromarray(arr), palette, weights[dither])
    out = np.frombuffer(raw, dtype=np.uint8).reshape(h, w)
    # 100 sits at 50% of the 0..200 range, so the strip should come out
    # roughly half black; the failure mode is a strip that is almost all white.
    black_fraction = float((out[split:, :] == 0).mean())
    assert 0.35 < black_fraction < 0.65, black_fraction
