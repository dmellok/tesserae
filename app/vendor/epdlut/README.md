# epdlut (vendored)

Waveform-table tools from "E-paper LUT research" by Jonas Niesner:
https://github.com/jonasniesner/epaper-lut-research

- Copied unmodified from `tools/epdlut/` at commit
  `af89926e44ad70445196c1870a623b22a3ccca64` (v1.0): `s6.py`, `charge.py`,
  `timing.py`, `lint.py`, `recipe.py`, `bwry.py`, `__init__.py`.
- Licence: MIT, see `LICENSE` in this folder. Each file keeps its SPDX header.
- Parts of that research build on findings by Nic Limper
  (https://github.com/nlimper); see the upstream README.

Do not edit these files. Tesserae's own code that calls them is
`app/waveforms.py`. No waveform tables are vendored: stock-derived tables are
built at run time from a panel's own read-back, which is never published.
