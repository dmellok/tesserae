"""Custom waveform tables: building from a stock set, and what gets refused.

No real waveform is used here. ``fake_set_73`` makes a stock-SHAPED set from
scratch: it copies only the row structure the recipes expect, not any panel's
data, and would not drive a panel. It is adapted from ``tests/synthetic.py``
in "E-paper LUT research" by Jonas Niesner
(https://github.com/jonasniesner/epaper-lut-research, MIT).
"""

from __future__ import annotations

import pytest

from app import waveforms
from app.vendor.epdlut import charge, s6
from app.vendor.epdlut.s6 import Phase, Row

RAILS = (0x1E, 0x18, 0x23, 0x3E)


def _balance(rows, volts):
    q = sum(volts[s6.norm_level(lv)] * n for r in rows for lv, n in r.segments()) / volts["S"]
    first = rows[0].phases[0]
    level, n = ("K", round(q)) if q > 0 else ("S", round(-q))
    first.level, first.tp = level, max(1, n)
    return rows


def fake_set_73(vcom: int = 0x0F, rate: int = 3, aligned: bool = False) -> bytes:
    """``aligned``: every slot's forming rows balance themselves, so no slot
    needs its lead pulse resized and row 0 has one length everywhere, as in a
    real set."""
    header = bytes([0xFF]) + bytes(s6.enc(c) for c in (*RAILS, vcom, rate))
    volts = charge.level_volts(dict(zip(charge.WEAK_ORDER, RAILS, strict=True)))
    forming = {
        0: [("K", 30), ("", 20), ("K", 40)],
        1: [("W", 50), ("", 5), ("W", 60)],
        2: [("S", 40), ("", 10), ("SK", 20)],
        3: [("SK", 60), ("S", 2), ("SK", 50)],
        5: [("SW", 40), ("K", 3), ("SW", 30)],
        6: [("WK", 50), ("", 10), ("WK", 40)],
    }
    if aligned:
        forming = {k: [("S", 30), ("", 5 + k), ("K", 30)] for k in forming}
    forming[4] = forming[1]  # stock copies slot 1 into the two spare codes
    forming[7] = forming[1]
    t = s6.blank_table(header)
    blocks = {}
    for k, segs in forming.items():
        lead = Row(1, 1, 11, [Phase("", 1), Phase("", 5), Phase("", 0),
                              Phase("S", 10), Phase("K", 10), Phase("", 0)])  # fmt: skip
        shake = Row(1, 40, 0, [Phase("S", 2), Phase("K", 2)] + [Phase("", 0)] * 4)
        rest = s6.pack(segs[:2]) + s6.pack(segs[2:])
        blocks[k] = [lead, shake, *rest] if aligned else _balance([lead, shake, *rest], volts)
    longest = max(s6.rows_frames(r) for r in blocks.values())
    for k, rows in blocks.items():
        short = longest - s6.rows_frames(rows)
        if short:
            rows.append(Row(1, 1, 0, [Phase("", short)] + [Phase("", 0)] * 5))
        s6.set_block(t, k, rows)
    lutc0 = Row(1, 1, 11, [Phase("", 6), Phase("", 0), Phase("", 0),
                           Phase("", 10), Phase("", 10), Phase("", 0)])  # fmt: skip
    lutc1 = Row(1, 40, 0, [Phase("", 2), Phase("", 2)] + [Phase("", 0)] * 4)
    pad = s6.pad_rows(longest - lutc0.frames() - lutc1.frames())
    s6.set_block(t, "LUTC", [lutc0, lutc1, *pad])
    return s6.finalize(t)


def test_fake_set_is_stock_shaped():
    stock = waveforms.inspect_stock_set(fake_set_73())
    assert stock.rails == RAILS
    assert stock.vcom == 0x0F
    assert stock.rate == 3
    assert stock.frames > 300
    assert len(stock.digest) == 16


def test_replica_is_the_set_itself_with_its_own_registers():
    raw = fake_set_73()
    built = waveforms.build_replica(raw)
    assert built.table == raw
    assert built.base_set == waveforms.set_digest(raw)
    assert built.pwr == bytes([0x3F, 0x00, *RAILS])
    assert built.vdcs == 0x0F
    assert built.pll == 3
    assert built.frames == built.stock_frames
    assert built.budget == 0


def test_fast_full_is_shorter_and_keeps_stock_registers():
    raw = fake_set_73()
    stock = waveforms.inspect_stock_set(raw)
    built = waveforms.build_fast_full(raw)
    assert built.recipe == "fast_full"
    assert len(built.table) == waveforms.TABLE_BYTES
    assert built.table != raw
    # 40 shake repeats of 4 frames, plus 4 of the 11 lead pairs of 20 frames.
    assert stock.frames - built.frames == 40 * 4 + 4 * 20
    # Registers are the stock set's own: nothing a recipe can raise.
    assert built.pwr == bytes([0x3F, 0x00, *RAILS])
    assert (built.vdcs, built.pll) == (stock.vcom, stock.rate)
    assert built.base_set == stock.digest
    assert built.budget == waveforms.FAST_FULL_BUDGET
    assert built.predicted_s is not None and built.predicted_s < 60


def test_fast_full_without_margin_drops_one_more_pair():
    raw = fake_set_73()
    assert (
        waveforms.build_fast_full(raw).frames - waveforms.build_fast_full(raw, margin=False).frames
        == 20
    )


def test_fast_full_uses_the_devices_own_frame_rate():
    built = waveforms.build_fast_full(fake_set_73(rate=2))
    assert built.pll == 2


def test_every_slot_of_a_built_table_is_balanced():
    built = waveforms.build_fast_full(fake_set_73())
    pwr = " ".join(f"{b:02X}" for b in built.pwr)
    report = charge.charge(built.table, pwr, "custom", codes=list(range(8)))
    assert all(abs(s["q_sf"]) <= 1.0 for s in report["slots"].values())
    assert s6.lutc_swing_bits(built.table) == []
    assert bytes(8) not in built.table


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        bytes(799),
        bytes(801),
        bytes(800),  # a data line stuck low
        b"\xff" * 800,  # a data line that never turned around
        bytes(range(256)) * 3 + bytes(32),
    ],
)
def test_bad_reads_are_not_stock_sets(raw):
    with pytest.raises(waveforms.WaveformError):
        waveforms.inspect_stock_set(raw)
    with pytest.raises(waveforms.WaveformError):
        waveforms.build_fast_full(raw)


def test_a_set_with_unequal_blocks_is_refused():
    raw = bytearray(fake_set_73())
    t = s6.decode_table(bytes(raw))
    s6.set_block(t, 5, s6.live_rows(t.slots[5].rows)[:-1])
    with pytest.raises(waveforms.WaveformError, match="differ in length"):
        waveforms.inspect_stock_set(s6.finalize(t))


def test_an_unknown_row_structure_is_refused_not_guessed():
    # Stock-shaped (equal blocks) but with no shake row for the recipe to trim.
    t = s6.blank_table(bytes([0xFF]) + bytes(s6.enc(c) for c in (*RAILS, 0x0F, 3)))
    rows = s6.pack([("S", 30), ("K", 30)])
    for k in ["LUTC", *range(8)]:
        s6.set_block(t, k, s6.pad_rows(60) if k == "LUTC" else rows)
    raw = s6.finalize(t)
    waveforms.inspect_stock_set(raw)  # shaped like a set
    with pytest.raises(waveforms.WaveformError, match="not one the recipe knows"):
        waveforms.build_fast_full(raw)


def test_an_unbalanced_set_is_refused():
    t = s6.decode_table(fake_set_73())
    rows = s6.live_rows(t.slots[0].rows)
    rows[0].phases[1].level = "K"  # five idle frames become five driven ones
    s6.set_block(t, 0, rows)
    raw = s6.finalize(t)
    waveforms.inspect_stock_set(raw)  # same length: still shaped like a set
    with pytest.raises(waveforms.WaveformError, match=r"charge|checks"):
        waveforms.build_replica(raw)
    with pytest.raises(waveforms.WaveformError, match=r"charge|checks"):
        waveforms.build_fast_full(raw)


def test_errors_never_carry_waveform_bytes():
    with pytest.raises(waveforms.WaveformError) as exc:
        waveforms.inspect_stock_set(b"\xff" * 800)
    assert "ff" * 8 not in str(exc.value).lower()


def _with_block(raw: bytes, k, rows) -> bytes:
    t = s6.decode_table(raw)
    s6.set_block(t, k, rows)
    return s6.finalize(t)


def test_spare_slots_may_be_empty_but_colour_slots_may_not():
    raw = _with_block(_with_block(fake_set_73(), 4, []), 7, [])
    assert waveforms.inspect_stock_set(raw).frames > 300
    waveforms.build_replica(raw)
    with pytest.raises(waveforms.WaveformError, match="differ in length"):
        waveforms.inspect_stock_set(_with_block(raw, 5, []))


def _swing(raw: bytes, row: int) -> bytes:
    """Set one VCOM bit in LUTC row ``row`` (what the E1002's stock set does
    in its second row)."""
    out = bytearray(raw)
    out[8 + 11 * row] &= ~(1 << 2) & 0xFF
    assert s6.lutc_swing_bits(bytes(out))
    return bytes(out)


def test_a_stock_lutc_that_swings_vcom_is_fine_as_a_replica():
    raw = _swing(fake_set_73(), 1)
    assert waveforms.build_replica(raw).table == raw


def test_a_vcom_swing_set_gets_the_row_removal_recipe():
    raw = _swing(fake_set_73(aligned=True), 1)
    stock = waveforms.inspect_stock_set(raw)
    built = waveforms.build_fast_full(raw)
    # Row 1 is the 40 x (S2 K2) phase: 160 frames, gone from every block.
    assert stock.frames - built.frames == 160
    assert s6.lutc_swing_bits(built.table) == []
    t = s6.decode_table(built.table)
    assert set(t.block_frames().values()) == {built.frames}
    # Rows are closed up: no live row ever follows a dead one.
    for block in [t.lutc, *t.slots]:
        live = [bool(r.M and r.frames()) for r in block.rows]
        assert live == sorted(live, reverse=True)
    # Net charge per slot is what stock had: the removed row was neutral.
    pwr = " ".join(f"{b:02X}" for b in built.pwr)
    before = charge.charge(raw, pwr, "custom", codes=list(range(8)))["slots"]
    after = charge.charge(built.table, pwr, "custom", codes=list(range(8)))["slots"]
    assert all(abs(before[k]["q_sf"] - after[k]["q_sf"]) < 1e-6 for k in range(8))
    assert built.pwr == bytes([0x3F, 0x00, *RAILS])


def test_row_removal_keeps_empty_spare_slots_empty():
    raw = _swing(_with_block(_with_block(fake_set_73(aligned=True), 4, []), 7, []), 1)
    t = s6.decode_table(waveforms.build_fast_full(raw).table)
    assert t.slots[4].frames() == 0 and t.slots[7].frames() == 0


def test_a_swing_in_the_first_row_is_refused():
    with pytest.raises(waveforms.WaveformError, match="first row"):
        waveforms.build_fast_full(_swing(fake_set_73(), 0))


def test_a_swing_over_a_row_that_carries_charge_is_refused():
    # Row 2 onward are the colour-forming rows: not neutral, so removing one
    # would unbalance the slot.
    with pytest.raises(waveforms.WaveformError, match=r"line up|neutral"):
        waveforms.build_fast_full(_swing(fake_set_73(aligned=True), 2))


def test_a_swing_over_rows_that_do_not_line_up_is_refused():
    # Here each slot's lead pulse has its own length, so "row 1" is a
    # different stretch of time in every slot.
    with pytest.raises(waveforms.WaveformError, match="line up"):
        waveforms.build_fast_full(_swing(fake_set_73(), 1))


def test_a_dynamic_rate_byte_is_kept_as_pll_08():
    built = waveforms.build_replica(fake_set_73(rate=8))
    assert built.pll == 0x08
