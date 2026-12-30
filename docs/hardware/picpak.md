# PicPak 4.2" BWRY

PicPak is a battery-powered e-paper frame. It runs community firmware by
[@varanu5](https://github.com/varanu5/picpak-tesserae-client) and connects directly to Tesserae.

## Firmware

The [`varanu5/picpak-tesserae-client`](https://github.com/varanu5/picpak-tesserae-client) firmware is maintained separately by
[@varanu5](https://github.com/varanu5). The firmware is stable, and the author continues to stress-test it.

[Compatibility notes](https://github.com/dmellok/tesserae/issues/61) cover what works, BWRY palette order, 2-bpp packing and the required vertical-scan flip.

With Online features on, Settings → Devices and the Firmware page check for newer releases through api.tesserae.ink.
An "update available" badge links to the release. Install updates with the web flasher below; over-the-air updates aren't supported.

## Flashing

The [PicPak Web Flasher](https://picpaktesserae.pages.dev) is the quickest way to install the firmware.
It uses Web Serial, your browser's serial connection. No build tools are needed.

1. Plug the PicPak in over USB.
2. Open the flasher in Chrome or Edge.
3. Pick the serial port and flash.

Then pair the device in Tesserae's Settings → Devices.

To build it yourself, follow the README in
[`varanu5/picpak-tesserae-client`](https://github.com/varanu5/picpak-tesserae-client).

## Panel specs

| Property | Value |
|---|---|
| Panel | 4.2" 4-colour BWRY e-paper |
| Resolution | 400 × 300 (landscape) |
| Gamut | `bwry_4` (black / white / red / yellow) |
| Wire format | `esp32_bin`, 2 bits per pixel in 4 Colors or 4 bits per pixel with a 12-byte header in Photo mode |
| Delivery | Local REST (`GET /api/v1/device/<id>/frame`) or encrypted relay |
| Device kind | `picpak_client` (firmware default) or `picpak_4_2` (hardware catalogue) |
| SKU manifest | `hardware/community/picpak_4_2.json` |

## Once paired

After its first check-in, the PicPak appears under Settings → Devices → Discovered. Assign it a page.

Set its sleep interval in device settings, from 30 s to 1 week.
The firmware reads this on each wake, so a longer interval takes effect on the next fetch.

## Experimental 16-colour Photo mode

After a compatible PicPak checks in, open **Settings → Devices → Calibration**
for that device. The display mode selector appears when the firmware reports
`picpak_chroma: 1`. Older firmware keeps the four-colour controls.

1. Choose **Chroma 16 · Photo (~30 s)** (called **16 Colors · Photo** on firmware 0.9.20). Start with **Profile A**.
2. Select **Last sent image** and preview the same photo with different
   calibrations. Keep the photo adjustments fixed while comparing them.
3. Adjust exposure, contrast and saturation as needed. **Reset adjustments**
   returns the sliders to 0, 100 and 100 respectively and keeps your selected
   profile. Photo mode uses Perceptual DBS automatically.
4. **Save display settings** applies to future images without refreshing the screen.
   To update the current photo, select **Last sent image** and click **Send to panel**.
   A sleeping PicPak fetches the frame on its next wake.

### Choosing a colour profile

In **16 Colors · Photo**, large solid areas that closely match a panel shade
use that shade directly. This keeps text and lines clean on white and
near-white backgrounds. Colours between shades still use a mix of dots.

All three profiles use the same Chroma 16 waveform. Changing profiles in
Tesserae requires no firmware update.

- **Profile A** is the default. Start here and keep photo adjustments fixed
  while comparing profiles.
- **Profile B** uses a second set of physical shades and measurements.
- **Profile C** uses individual full-screen measurements of the same 16
  physical shades as A. It has its own black point, white point, shadow range
  and corrections for neighbouring pixels. Compare it with A using a photo
  with detail in the shadows.

To check the physical shades, choose **Palette swatches** under **Preview source**.
Use **Preview** to see the selected calibration or **Send to panel** to show the
4×4 grid on the next wake. Shades run from 1 to 16 in reading order, without
photo adjustments or dithering. Profiles A and C send the same physical chart.
Their previews and dithered photos can differ because their calibrations differ.
Sending a test leaves the saved profile unchanged. After you send a swatch
chart, **Last sent image** still selects the photo you were comparing.

### Refresh and firmware

The PicPak uses its own waveform. The refresh takes about 30 seconds and
varies with temperature. To restore the usual controls, pick a four-colour
mode and save. Tesserae keeps your Photo settings for next time.

Firmware 0.9.21 syncs the mode between Calibration and the setup portal.
Native is the fresh-install default. The other modes are 5 s, 10 s and
Chroma 16. The selected waveform also draws built-in screens. The PicPak
reports its choice and revision on check-in. A newer revision wins, with
Tesserae breaking ties. Relay and MQTT changes may take an extra wake.

Docker builds include the encoder. A manual installation needs a working
`cc` and C development headers when Photo mode is first used. On macOS,
install Xcode Command Line Tools. On Debian or Ubuntu, install
`build-essential`. Four-colour rendering needs no Photo encoder. If the encoder cannot load
when the setup portal requests Photo mode, the server keeps the previous
four-colour speed or returns to Native and logs the reason.

The shared encoder in `app/chroma/` uses the same 16 measured shades for
tint mapping and dithering of 400 × 300 BWRY photos. The PicPak adapter in
`app/chroma/picpak/` checks firmware support and packs the PPC1 header.
Its `model.json` holds the default tone settings and glass properties.
Each `profile_*.json` holds one calibration and its shade mapping.
The `tone` section in `profile_c.json` overrides the default black and white
points and shadow range for Profile C only. Other displays need their own adapter, measurements and compatible firmware.
