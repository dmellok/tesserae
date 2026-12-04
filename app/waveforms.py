"""Custom e-paper waveform tables (EXPERIMENTAL, off by default).

A custom waveform can permanently damage an e-paper panel and voids its
warranty. Everything here sits behind the ``custom_waveforms`` switch and a
per-device opt-in, and is use-at-your-own-risk: Tesserae is not responsible
for damage to a panel.

What this module does: take the stock waveform set a device read back from
its OWN panel controller, and build a faster table from it by the published
recipe. It never invents a waveform and it holds no tables of its own.

The format knowledge, the recipes and the checks are from "E-paper LUT
research" by Jonas Niesner (https://github.com/jonasniesner/epaper-lut-research),
vendored unmodified in ``app/vendor/epdlut`` (MIT). Parts of that work build on
findings by Nic Limper (https://github.com/nlimper). The research was done on
one 7.3in panel at 20-30 deg C; every number it gives is provisional.

Rules this module keeps, from that project's safety notes:

- A table is built only from the set the panel is running NOW. The set is
  identified by digest, and a table names the set it came from, so the device
  can refuse a table once its temperature band (and so its set) has moved.
- The registers written with a table (rails, VCOM, frame rate) are the stock
  set's own values, read from its header. Nothing here can raise a voltage.
- Every table passes the upstream lint (charge balance, hang patterns, no
  VCOM swing) plus a stricter all-slots charge check before it is handed out.
  The firmware runs its own gate again; this one only stops us offering a
  table the device would refuse.
- A stock set is the panel maker's data. It is kept with the device's own
  state and never published, logged or sent anywhere else.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from app.vendor.epdlut import charge, lint, recipe, s6, timing

#: Controller class this module knows: single-chip Spectra 6, 800-byte table
#: at register 0x20, as on the 7.3in panels.
CLASS_S6_800 = "s6-800"

TABLE_BYTES = s6.TABLE_LEN

#: PWR (0x01) data bytes 0-1 on the 7.3in class; bytes 2-5 are the weak rails.
_PWR_PREFIX_73 = "3F 00"

#: Longest refresh we will hand out, in frames. The firmware gives a custom
#: table 60 s of BUSY; at the slowest stock frame time that is about 2500.
MAX_FRAMES = 2500

#: Stock full refreshes the research suggests between fast ones.
FAST_FULL_BUDGET = 10


class WaveformError(ValueError):
    """The set or the table built from it cannot be used. The message is safe
    to show an operator; it never contains waveform bytes."""


@dataclass(frozen=True)
class StockSet:
    """What a stock set says about itself (no waveform data)."""

    digest: str
    rails: tuple[int, int, int, int]  # VSH_LV, VSL_LV, VSH_LV2, VSL_LV2 codes
    vcom: int  # VDCS code that keeps the stock VCOM in custom mode
    rate: int  # header rate byte: 0-7 a fixed code, 8 = taken from the LUTC rows
    frames: int  # refresh length in frames


@dataclass(frozen=True)
class BuiltTable:
    recipe: str
    table: bytes = field(repr=False)
    digest: str
    base_set: str  # digest of the stock set it was built from
    pwr: bytes  # 6 data bytes for PWR (0x01)
    vdcs: int
    pll: int  # what the timing estimate assumed; the device keeps its own init value
    frames: int
    stock_frames: int
    predicted_s: float | None  # from the research's 7.3in frame-time model
    budget: int  # custom refreshes allowed before a stock one


def set_digest(raw: bytes) -> str:
    return hashlib.sha256(bytes(raw)).hexdigest()[:16]


def inspect_stock_set(raw: bytes) -> StockSet:
    """Validate a read-back and describe it. Raises WaveformError when the
    bytes are not a stock-shaped set (a bad read looks like anything else)."""
    raw = bytes(raw)
    if len(raw) != TABLE_BYTES:
        raise WaveformError(f"a stock set is {TABLE_BYTES} bytes, got {len(raw)}")
    if raw[0] != 0xFF:
        raise WaveformError("not a stock set: the first byte is not FF")
    t = s6.decode_table(raw)
    lengths = t.block_frames()
    frames = lengths["LUTC"]
    # The colour slots match the LUTC. The two spare slots (4 and 7) may match
    # or be empty: the research's 7.3in fills them, the E1002's leaves them out.
    for k in range(8):
        if lengths[k] != frames and not (k in (4, 7) and lengths[k] == 0):
            raise WaveformError("not a stock set: its blocks differ in length (a bad read)")
    if not 0 < frames <= MAX_FRAMES * 2:
        raise WaveformError(f"not a stock set: {frames} frames")
    rails = tuple(t.header_rail_codes())
    return StockSet(
        digest=set_digest(raw),
        rails=rails,  # type: ignore[arg-type]
        vcom=s6.val(raw[5]),
        rate=s6.val(raw[6]),
        frames=frames,
    )


def _all_slots_balanced(table: bytes, pwr: str) -> list[str]:
    """The firmware refuses a table when ANY slot with frames is off balance,
    declared as used or not. Apply the same rule here."""
    report = charge.charge(table, pwr, "custom", codes=list(range(8)))
    return [
        f"slot {k}: |q| {abs(s['q_sf']):.2f} S-frames"
        for k, s in report["slots"].items()
        if s["frames"] and abs(s["q_sf"]) > 1.0 + 1e-9
    ]


def _registers(raw: bytes, stock: StockSet) -> str:
    """PWR bytes for a table derived from ``raw``: the fixed prefix plus the
    set's own weak-rail codes."""
    pwr = recipe.pwr_from_header(raw, _PWR_PREFIX_73)
    if tuple(charge.pwr_data(pwr)[2:6]) != stock.rails:
        raise WaveformError("rail codes do not match the stock set")
    return pwr


def _check(name: str, table: bytes, raw: bytes, stock: StockSet, budget: int) -> BuiltTable:
    table = bytes(table)
    if len(table) != TABLE_BYTES:
        raise WaveformError(f"{name}: built table is {len(table)} bytes")
    pwr = _registers(raw, stock)
    pll = stock.rate if stock.rate <= 8 else 0x08
    # Some stock sets swing VCOM in their LUTC (the E1002's does). A table may
    # keep that only when its LUTC is byte for byte the stock one (bytes 7-95),
    # which is also the firmware's rule.
    own_lutc = table[7:96] == bytes(raw)[7:96]
    result = lint.lint_s6(table, "7.3", pwr, pll, allow_vcom_swing=own_lutc)
    if not result["pass"]:
        raise WaveformError(f"{name}: failed the waveform checks: " + "; ".join(result["fail"]))
    unbalanced = _all_slots_balanced(table, pwr)
    if unbalanced:
        raise WaveformError(f"{name}: not charge balanced: " + "; ".join(unbalanced))
    frames = s6.decode_table(table).refresh_frames()
    if not 0 < frames <= MAX_FRAMES:
        raise WaveformError(f"{name}: {frames} frames is outside what the firmware waits for")
    return BuiltTable(
        recipe=name,
        table=table,
        digest=hashlib.sha256(table).hexdigest()[:16],
        base_set=stock.digest,
        pwr=bytes(charge.pwr_data(pwr)),
        vdcs=stock.vcom,
        pll=pll,
        frames=frames,
        stock_frames=stock.frames,
        predicted_s=timing.refresh_s(table, "7.3", pll),
        budget=budget,
    )


def build_replica(raw: bytes) -> BuiltTable:
    """The stock set itself, to be run in custom mode. It changes nothing on
    the glass: it is the acceptance test for a device's upload path."""
    stock = inspect_stock_set(raw)
    return _check("replica", bytes(raw), bytes(raw), stock, budget=0)


def _drop_vcom_rows(raw: bytes) -> bytes:
    """Tesserae's own recipe, for stock sets whose LUTC swings VCOM (the
    reTerminal E1002's does; the research's 7.3in did not).

    Such a set has one phase in which VCOM itself is toggled while every slot
    runs the same charge-neutral row. Remove that row from every block and
    close the gap: the lead pulse, the ordinary shake and every colour-forming
    row stay as stock, and so does each slot's net charge. With no VCOM swing
    left, a pixel whose slot is empty is no longer disturbed, so the same
    table also holds unchanged pixels.

    Bench result, one E1002 at about 22 deg C, judged by eye: 1070 frames in
    place of 1400 (22.4 s against 29.1 s), colours normal, held half clean.

    Rows are closed up, never left in place with a zero repeat count: the
    controller ends a block at a dead row instead of skipping it.
    """
    t = s6.decode_table(raw)
    swing = sorted({row for row, _, _ in s6.lutc_swing_bits(raw)})
    swing = [r for r in swing if t.lutc.rows[r].M and t.lutc.rows[r].frames()]
    if not swing:
        raise WaveformError("this set does not swing VCOM; nothing to remove")
    if 0 in swing:
        raise WaveformError("this set swings VCOM in its first row: not a structure we know")
    pwr = recipe.pwr_from_header(raw, _PWR_PREFIX_73)
    volts = recipe.volts(pwr)
    colour_slots = [k for k in range(8) if t.slots[k].frames()]
    for r in swing:
        window = t.lutc.rows[r].frames()
        start = sum(x.frames() for x in t.lutc.rows[:r])
        for k in colour_slots:
            rows = t.slots[k].rows
            if rows[r].frames() != window or sum(x.frames() for x in rows[:r]) != start:
                raise WaveformError(f"slot {k}: its rows do not line up with the VCOM phase")
            if abs(recipe.q_rows([rows[r]], volts)) > 0.5:
                raise WaveformError(f"slot {k}: the VCOM phase is not charge neutral there")
    for k in ["LUTC", *colour_slots]:
        rows = t.block(k).rows
        if any(not (x.M and x.frames()) for x in rows[: max(swing) + 1]):
            raise WaveformError("a dead row sits before the VCOM phase: not a structure we know")
        s6.set_block(t, k, [x for i, x in enumerate(rows) if i not in swing])
    return s6.finalize(t, last_byte=raw[799])


def build_fast_full(raw: bytes, *, margin: bool = True) -> BuiltTable:
    """A faster full refresh built from the stock set, by whichever recipe
    fits its structure. Needs a stock refresh every ``FAST_FULL_BUDGET``.

    - A set whose LUTC swings VCOM: ``_drop_vcom_rows`` (about a quarter
      shorter on the E1002). ``margin`` has no effect.
    - Otherwise the research's shake trim: the flashing "shake" removed and
      every colour-forming row kept (F1e, or F1d with ``margin=False``, which
      sits on the floor it measured).
    """
    stock = inspect_stock_set(raw)
    if s6.lutc_swing_bits(bytes(raw)):
        try:
            table = _drop_vcom_rows(bytes(raw))
        except (ValueError, AssertionError) as exc:
            raise WaveformError(f"could not build a fast table: {exc}") from None
        built = _check("fast_full", table, bytes(raw), stock, budget=FAST_FULL_BUDGET)
        if built.frames >= stock.frames:
            raise WaveformError("the fast table is no shorter than stock")
        return built
    drop = 4 if margin else 5
    try:
        table = recipe.fast73(bytes(raw), row0_drop=drop)
    except SystemExit as exc:  # the recipe refuses row structures it does not know
        raise WaveformError(f"this panel's stock set is not one the recipe knows: {exc}") from None
    except (ValueError, AssertionError) as exc:
        raise WaveformError(f"could not build a fast table: {exc}") from None
    built = _check("fast_full", table, bytes(raw), stock, budget=FAST_FULL_BUDGET)
    if built.frames >= stock.frames:
        raise WaveformError("the fast table is no shorter than stock")
    return built
