# Native grayscale on the reTerminal E1003

[Diagnostic scene](../../examples/native/gray16-diagnostic.json) · [Willow House](../../examples/native/willow-house.json)

Both scenes use local example values. Preview them as drafts.

## Where the four shades came from

- The server mapped every grayscale gamut to `ink4`. Browser, editor and host output reduced L8 pixels to four
  values. Native pictures could already have been processed for a smaller palette before LVGL blended them.
- Firmware chose the four-grey theme for the E1003, including its palette restrictions. It already had a
  4-bit IT8951 frame. Its position-dependent Bayer conversion could give two different codes for one flat
  input tone. Fast refresh also made the result dependent on which update was requested.
- LVGL's build enables software L8 drawing. The native e-paper display sets `LV_COLOR_FORMAT_L8` explicitly.
  The global `LV_COLOR_DEPTH 16` setting does not cap an L8 draw buffer at four shades.

## Current path

The server's advisory schema lives in `app/native_scene_keys.py` and `app/native_lint.py`. Existing documents
remain readable. The renderer resolves theme names, literal `#RGB` and `#RRGGBB`, and bound colours. On
the E1003 the palette and accent can override the paper defaults. Native pictures for `ink4` and `ink16`
arrive as one luma byte per pixel. RGB to luma uses `(77R + 151G + 28B) >> 8`. LVGL composites the scene
including text edges and opacity in L8. After blending, the target chooses the nearest evenly spaced shade.

| Output | Bits per pixel | Endpoints and spacing |
| --- | ---: | --- |
| ink2 | 1 | 0, 255 |
| ink4 | 2 | 0, 85, 170, 255 |
| ink16 | 4 | 0 to 255 in steps of 17 |

The E1003 packer applies `(luma + 8) / 17` with integer division. No dithering. Pixel zero occupies the high
nibble. Black is 0, white is 15. The ED103TC2 driver reverses the row and swaps each byte's nibbles for
the horizontal mirror. Both transfers use the same helper. The direct L8 surface takes 2,628,288 bytes
and the existing packed frame takes 1,314,144 bytes. Only an explicit A2 preview needs another packed buffer.
The driver falls back to GC16 if that allocation fails.

The firmware heartbeat may report `native_grayscale_levels`. Otherwise the server uses the panel catalogue.
An older firmware build may lack these features even when the catalogue correctly describes the display.
Check `list_devices().devices[].native` or `get_native_scene().capabilities` for palette, bit depth, primitives,
colour formats and E1003 refresh settings. LCD and six-colour paper retain their colour paths.
Use the native guide for paint options including `ellipse`, `track_style`, `thumb_style`, `fill_style`,
`disabled_bind` and `disabled_style`. A circle is an ellipse with equal sides. Its touch area is rectangular.

### Refresh behaviour

[Seeed's E1003 guide](https://wiki.seeedstudio.com/reterminal_e10xx_with_arduino/) describes the IT8951 and GC16.
The [waveform reference](https://files.waveshare.com/upload/c/c4/E-paper-mode-declaration.pdf) distinguishes
GC16 from binary A2. Mode indices vary with the panel's waveform table. The E1003 driver's recorded sweep
in `src/panel/drivers/it8951_gray.c` identifies the fast modes by timing. Timing alone cannot establish
how many distinct tones those modes print.

| Scene setting | Touch response | Settled output |
| --- | --- | --- |
| Omit `glass` or use `"clean"` | GC16, mode 2 | GC16 |
| `"quick"` or `"quick-only"` | Mode 5, tonal fidelity unverified | GC16 for grey changes. Quick also cleans binary edits. |
| `"quickest"` or `"quickest-only"` | A2, mode 6, binary | GC16 even for binary edits to restore adjacent greys |

The initial frame uses full GC16. Changes use a horizontally aligned window in multiples of four pixels.
Fast touch updates that need a clean pass accumulate a window until the finger is up and the screen has been
idle for 900 ms. Preview shows the final frame. It cannot represent the transitional waveform, reflectance,
temperature effects or ghosting.

## Rebuild

Run from the Tesserae server root. Set `fw` to a firmware checkout with the E1003 driver
and `TESSERAE_NATIVE_DIR` to the renderer it pins. Firmware 1.78.0 pins renderer ac45d2e.
Use CMake, Ninja, a C11 compiler, Node, Emscripten, PlatformIO and Python with Chromium.

Activate the Emscripten SDK in this shell and build both preview files together.
Keep the renderer path exported for PlatformIO. Clean the affected build environments first if switching sources.

```sh
native="$TESSERAE_NATIVE_DIR"
cmake -S "$native" -B "$native/build" -G Ninja -DBUILD_TESTING=ON
cmake --build "$native/build"
ctest --test-dir "$native/build" --output-on-failure
emcmake cmake -S "$native" -B "$native/build-wasm" -G Ninja
cmake --build "$native/build-wasm"
cp "$native/build-wasm/tn.js" "$native/build-wasm/tn.wasm" static/native/
sh scripts/native-ink16/check.sh "$native" "$fw"
(cd "$fw" && pio run -e seeed-reterminal-e1003 -e seeed-reterminal-sticky)
uv run --with 'aiortc>=1.10,<2' python -m pytest -q tests/test_native*.py tests/test_control_panels.py tests/test_device_native_backfill.py
(cd packages/tesserae-mcp && uv run --frozen --extra dev pytest -q)
```

The check runs the shipped WASM, tests bindings and touches, compiles the firmware packing tests, then
compares every pixel in the full diagnostic after host LVGL rendering, firmware packing and row mirroring.
The expected ramp is 16 solid runs of 117 pixels. Generate two local previews with this command.

```sh
for name in gray16-diagnostic willow-house; do
  "$native/build/tn-render" "examples/native/$name.json" "examples/native/$name.png" \
    --size 1872x1404 --glass ink16 --time 09:41 --at 200
done
```

## Deployment and hardware acceptance

1. Back up the server's data directory and retain the previous server and board builds. Restart a source
   installation from this tree, or run `docker build -t tesserae:ink16 .` and set the existing Compose service's
   image to `tesserae:ink16`, keeping its original `/app/data` volume. From the deployed Compose directory
   run `docker compose up -d --no-deps --pull never tesserae`. Refresh the editor. If using the local MCP
   bridge, reinstall from `packages/tesserae-mcp` in its existing environment and restart the client.
2. Enable **Settings → System → Features → Native screens**. Preview the diagnostic with
   `render_native_preview` using the scene JSON as a draft and the E1003 as target. Check the detected
   profile is `ink16`. Keep the device's original panel and use a separate test panel for device checks.
3. The application image is `$fw/.pio/build/seeed-reterminal-e1003/firmware.bin`. It is not a merged
   factory image. Confirm the board, serial port, compatible native partition layout and backup before
   installation. **Only after explicit approval** use the project's upload procedure from the firmware
   tree with the same renderer override, e.g. `pio run -e seeed-reterminal-e1003 -t upload --upload-port "$PORT"`.
4. On hardware, confirm the heartbeat reports 16. Show the diagnostic in clean mode. Check the initial
   GC16 refresh under steady light. Read 0 on the black left edge through 15 on the white right edge.
   Inspect all adjacent tones, especially 0/1 and 14/15, for merging, stripes, speckle and inversion.
5. Move the slider and toggle the switch. Check mode 2 in the serial log and compare partially refreshed
   shades and edges to the same state after a whole refresh. Check both orientations, touch alignment,
   disabled actions and live value changes. Repeat in both fast modes and check the idle GC16 pass restores
   greys and neighbours. Record any ghosting and the board's waveform version. If windowed GC16 loses
   levels on that unit, use a whole GC16 refresh for acceptance and report the discrepancy before rollout.

No physical display measurements are included in the automated results.
