## Supported hardware

These tables pair each model with its client. A tick means the maintainer or a
community member confirmed it on physical hardware. TBD means a client and
profile exist but a frame on the device has yet to be confirmed.

See [Hardware SKUs](#hardware-skus) for the server’s model IDs and
[renderer test results](#whats-been-tested-on-real-hardware) for bench notes.

### Seeed Studio models

The reTerminal E-Series and XIAO ePaper family run [Tesserae's own firmware](https://github.com/dmellok/tesserae-device-firmware). Flash from the browser at [tesserae.ink/flash](https://tesserae.ink/flash) (Chrome / Edge, Web Serial, no toolchain). Battery-powered, no assembly required.

> **Affiliate links.** Tagged Seeed links pay a small commission to the project and give you a discount at checkout.
> The code **TESSERAE** gives a discount at seeedstudio.com on the reTerminal E-Series, reTerminal Sticky and OpenDisplay kits.
> The commission does not affect which panels are listed or their test results. Untagged links are plain product links.

| Model | Panel | Client | Status |
|---|---|---|---|
| [reTerminal E1001](https://www.seeedstudio.com/reTerminal-E1001-p-6534.html?sensecap_affiliate=YcT0R1h&referring_service=link) | 7.5" mono, 800×480 | [tesserae-device-firmware](https://github.com/dmellok/tesserae-device-firmware) | ✅ |
| [reTerminal E1002](https://www.seeedstudio.com/reTerminal-E1002-p-6533.html?sensecap_affiliate=YcT0R1h&referring_service=link) | 7.3" Spectra 6, 800×480 | [tesserae-device-firmware](https://github.com/dmellok/tesserae-device-firmware) | ✅ |
| [reTerminal E1003](https://www.seeedstudio.com/reTerminal-E1003-p-6731.html?sensecap_affiliate=YcT0R1h&referring_service=link) | 10.3" mono, 16-level grey, 1872×1404 | [tesserae-device-firmware](https://github.com/dmellok/tesserae-device-firmware) | ✅ |
| [reTerminal E1004](https://www.seeedstudio.com/reTerminal-E1004-p-6692.html?sensecap_affiliate=YcT0R1h&referring_service=link) | 13.3" Spectra 6, 1200×1600 | [tesserae-device-firmware](https://github.com/dmellok/tesserae-device-firmware) | ✅ |
| [reTerminal Sticky](https://www.seeedstudio.com/reTerminal-Sticky-p-6861.html?sensecap_affiliate=YcT0R1h&referring_service=link) | 3.97" mono, 4-level grey, 480×800 portrait | [tesserae-device-firmware](https://github.com/dmellok/tesserae-device-firmware) | ✅ |
| [XIAO ePaper EE02](https://www.seeedstudio.com/XIAO-ePaper-DIY-Kit-EE02-for-13-3-Spectratm-6-E-Ink.html?sensecap_affiliate=YcT0R1h&referring_service=link) | 13.3" Spectra 6, 1200×1600 | [tesserae-device-firmware](https://github.com/dmellok/tesserae-device-firmware) | ✅ |
| [XIAO ePaper DIY Kit (EE02)](https://www.seeedstudio.com/XIAO-ePaper-DIY-Kit-7-09inch-Color-ePaper-Display-p-7074.html) | 7.09" Spectra 6, 1200×1600 | [tesserae-device-firmware](https://github.com/dmellok/tesserae-device-firmware) | TBD |
| [XIAO ePaper EE03](https://www.seeedstudio.com/XIAO-ePaper-DIY-Kit-EE03-for-10-3-Monochrome-ePaper-Display.html?sensecap_affiliate=YcT0R1h&referring_service=link) | 10.3" mono, 16-level grey, 1872×1404 | [tesserae-device-firmware](https://github.com/dmellok/tesserae-device-firmware) | TBD |
| [XIAO 7.5" ePaper Panel](https://www.seeedstudio.com/XIAO-7-5-ePaper-Panel-p-6416.html) | 7.5" mono, 800×480 | [tesserae-device-firmware](https://github.com/dmellok/tesserae-device-firmware) | TBD |
| [TRMNL 7.5" OG DIY Kit](https://www.seeedstudio.com/TRMNL-7-5-Inch-OG-DIY-Kit-p-6481.html?sensecap_affiliate=YcT0R1h&referring_service=link) | 7.5" mono, 800×480 | TRMNL firmware | ✅ via BYOS |
| [OpenDisplay 4.26" Mono Kit](https://www.seeedstudio.com/OpenDisplay-4-26-Mono-Kit-p-7032.html?sensecap_affiliate=YcT0R1h&referring_service=link) | 4.26" mono, 800×480 | OpenDisplay firmware, over [Bluetooth LE](https://docs.tesserae.ink/install/opendisplay/) | ✅ |
| [OpenDisplay 7.3" Color Kit](https://www.seeedstudio.com/OpenDisplay-7-3-Color-Kit-p-7031.html?sensecap_affiliate=YcT0R1h&referring_service=link) | 7.3" Spectra 6, 800×480 | OpenDisplay firmware, over [Bluetooth LE](https://docs.tesserae.ink/install/opendisplay/) | ✅ |

### M5Stack models

The PaperS3's screen has no controller chip. The ESP32-S3 drives the glass
directly and the 16 grey levels come from a waveform table in the firmware
rather than from the panel. Greyscale tuning is therefore a firmware change.
Partial refresh is not implemented yet, so this panel has no tap echo or
on-device touch controls, and its touch digitiser is not wired up.

The PaperS3 link goes to M5’s documentation for existing owners.

The original **M5Paper** (pre-S3, classic ESP32-D0WDQ6-V3) drives the same
4.7" glass through an IT8951 controller over SPI, so it reuses the reTerminal
E1003's greyscale driver. This entry is also for existing owners.

The **PaperMono** (2026, Pro and Lite) is a 3.97" 480x800 4-level greyscale
handheld on the reTerminal Sticky's controller family, so it reuses that
driver and wire format. Its panel rails sit behind an I2C IO expander and
its battery is read from the on-board PMIC. Confirmed on hardware. Touch,
microSD and the frontlight are not wired yet.

| Model | Panel | Client | Status |
|---|---|---|---|
| [M5Paper](https://docs.m5stack.com/en/core/m5paper) | 4.7" mono, 16-level grey, 960×540 (IT8951) | [tesserae-device-firmware](https://github.com/dmellok/tesserae-device-firmware) | ✅ |
| [PaperS3](https://docs.m5stack.com/en/core/PaperS3) | 4.7" mono, 16-level grey, 960×540 | [tesserae-device-firmware](https://github.com/dmellok/tesserae-device-firmware) | TBD |
| [PaperMono / PaperMono Lite](https://docs.m5stack.com/en/core/PaperMono) | 3.97" mono, 4-level grey, 480×800 portrait (SSD1677) | [tesserae-device-firmware](https://github.com/dmellok/tesserae-device-firmware) | ✅ |

### Pimoroni Inky

> **Affiliate links.** Tagged Pimoroni Inky Frame and Inky Impression links pay a small commission to the project.
> The commission does not affect which panels are listed or their test results. Untagged links are plain product links.

| Panel | Resolution | Client | Status |
|---|---|---|---|
| [Inky Impression 4"](https://collabs.shop/ko5ulg) (6-colour Spectra 6) | 600×400 | [tesserae-device-pi](https://github.com/dmellok/tesserae-device-pi) | ✅ |
| Inky Impression 4" (legacy 7-colour ACeP) | 640×400 | [tesserae-device-pi](https://github.com/dmellok/tesserae-device-pi) | ✅ |
| [Inky Impression 5.7"](https://shop.pimoroni.com/products/inky-impression-5-7) (7-colour ACeP) | 600×448 | [tesserae-device-pi](https://github.com/dmellok/tesserae-device-pi) | ✅ |
| [Inky Impression 7.3"](https://collabs.shop/ko5ulg) (6-colour Spectra 6) | 800×480 | [tesserae-device-pi](https://github.com/dmellok/tesserae-device-pi) | ✅ |
| [Inky Impression 13.3"](https://collabs.shop/ko5ulg) (6-colour Spectra 6) | 1600×1200 | [tesserae-device-pi](https://github.com/dmellok/tesserae-device-pi) | ✅ |
| Inky [pHAT](https://shop.pimoroni.com/products/inky-phat) / [wHAT](https://shop.pimoroni.com/products/inky-what) | various | [tesserae-device-pi](https://github.com/dmellok/tesserae-device-pi) | works via `pi_png` |

The Inky Frame and the Badgers carry their own microcontroller, so they need no
Raspberry Pi. The Inky Frame runs
[tesserae-device-inkyframe](https://github.com/dmellok/tesserae-device-inkyframe)
with phone setup, button letters and signed over-the-air updates.
The Pico SDK firmware is a fork of Carl Partridge’s client. Flash it from the browser
at [tesserae.ink/flash/inky-frame](https://tesserae.ink/flash/inky-frame)
(Chrome / Edge, WebUSB, no toolchain). The Badgers run
[tesserae-device-badger](https://github.com/dmellok/tesserae-device-badger), an
app inside the badge's own launcher, so the badge keeps its other apps.

> **Affiliate links.** Tagged Pimoroni Inky Frame and Inky Impression links pay a small commission to the project.
> The commission does not affect which panels are listed or their test results. Untagged links are plain product links.

| Panel | Resolution | Client | Status |
|---|---|---|---|
| [Inky Frame 7.3"](https://collabs.shop/7ab9wa) (6-colour Spectra 6, Pico 2 W) | 800×480 | [tesserae-device-inkyframe](https://github.com/dmellok/tesserae-device-inkyframe) | ✅ |
| Inky Frame 7.3" (legacy 7-colour ACeP) | 800×480 | [tesserae-device-inkyframe](https://github.com/dmellok/tesserae-device-inkyframe) | TBD |
| [Badger 2350](https://shop.pimoroni.com/products/badger-2350) | 264×176, 4-level grey | [tesserae-device-badger](https://github.com/dmellok/tesserae-device-badger) | ✅ |
| [Badger 2040 W](https://shop.pimoroni.com/products/badger-2040-w) | 296×128, mono | [tesserae-device-badger](https://github.com/dmellok/tesserae-device-badger) | TBD |

### Waveshare models

| Panel | Resolution | Client | Status |
|---|---|---|---|
| [Waveshare 13.3" Spectra 6 (ESP32-S3)](https://www.waveshare.com/esp32-s3-epaper-13.3e6.htm) | 1200×1600 | [esp32-bin](https://github.com/dmellok/tesserae-device-esp32-bin) | ✅ |
| [Waveshare 7.3" PhotoPainter (ESP32-S3)](https://www.waveshare.com/esp32-s3-photopainter.htm) | 800×480 | [photopainter-7.3-bin](https://github.com/dmellok/tesserae-device-photopainter-7.3-bin) | ✅ |
| [Waveshare 4.2" B/W (ESP32)](https://www.waveshare.com/4.2inch-e-paper-module.htm) | 400×300 | [esp32-bw](https://github.com/dmellok/tesserae-device-esp32-bw) | TBD |

### Xteink (e-readers)

Xteink's X-series e-readers run [CrossInk](https://github.com/uxjulia/CrossInk)
firmware with Tesserae client support. The reader paints its dashboard as
a sleep screen when it goes to sleep.

| Model | Panel | Client | Status |
|---|---|---|---|
| Xteink X3 (4-level grayscale) | 792×528, gray | CrossInk | ✅ |
| Xteink X3 (mono) | 792×528, mono | CrossInk | TBD |
| Xteink X4 | 800×480, mono | CrossInk | ✅ |
| Xteink X4 (4-level grayscale) | 800×480, gray | CrossInk | ✅ |
| Xteink X4 Pro | 800×480, mono | CrossInk | TBD |

### Community clients

Community-authored clients, contributed and maintained by their authors (not in the Tesserae org). Thanks to everyone building these.

| Panel | Resolution | Client | Status |
|---|---|---|---|
| [PicPak 4.2" BWRY](https://docs.tesserae.ink/hardware/picpak/) | 400×300 (4-colour BWRY) | [picpak-tesserae-client](https://github.com/varanu5/picpak-tesserae-client) by [@varanu5](https://github.com/varanu5) | ✅ |
| [ZecTrix NOTE4C Devkit](https://docs.tesserae.ink/hardware/note4c/) | 400×300 (4-colour BWRY) | [note4c-tesserae-client](https://github.com/varanu5/zectrix-note4c-devkit-tesserae-client) by [@varanu5](https://github.com/varanu5) | ✅ |
| [Soldered Inkplate 10](https://soldered.com/products/inkplate-10) | 1200×825 (9.7" 16-level grey) | [tesserae.inkplate](https://github.com/partridgeworks/tesserae.inkplate) by [@partridgeworks](https://github.com/partridgeworks) | ✅ |
| [Soldered Inkplate 6COLOR](https://soldered.com/products/inkplate-6color-e-paper-display) | 600×448 (5.85" 7-colour ACeP) | [inkplate-tesserae-driver](https://github.com/ripking/inkplate-tesserae-driver) by [@ripking](https://github.com/ripking) | ✅ |
| [Soldered Inkplate 13SPECTRA](https://soldered.com/products/inkplate-13spectra) | 1600×1200 (13.3" Spectra 6) | [inkplate-tesserae-driver](https://github.com/ripking/inkplate-tesserae-driver) by [@ripking](https://github.com/ripking) | ✅ |
| [Pimoroni Inky Frame 7.3"](https://shop.pimoroni.com/products/inky-frame-7-3) (7-colour ACeP) | 800×480 | [tesserae.inkyframe](https://github.com/partridgeworks/tesserae.inkyframe) by [@partridgeworks](https://github.com/partridgeworks) | ✅ |
| Pimoroni Inky Frame 7.3" (6-colour Spectra 6) | 800×480 | [tesserae.inkyframe](https://github.com/partridgeworks/tesserae.inkyframe) by [@partridgeworks](https://github.com/partridgeworks) | TBD |
| [reMarkable 2](https://remarkable.com/products/remarkable-2) | 1404×1872 (10.3" 16-level grey) | [tesserae.remarkable](https://github.com/partridgeworks/tesserae.remarkable) by [@partridgeworks](https://github.com/partridgeworks) | ✅ |
| [reMarkable 1](https://remarkable.com) | 1404×1872 (10.3" 16-level grey) | [tesserae.remarkable](https://github.com/partridgeworks/tesserae.remarkable) by [@partridgeworks](https://github.com/partridgeworks) | TBD |
| [reMarkable Paper Pro](https://remarkable.com/products/remarkable-paper/pro) | 1620×2160 (11.8" colour) | [tesserae.remarkable](https://github.com/partridgeworks/tesserae.remarkable) by [@partridgeworks](https://github.com/partridgeworks) | TBD |

### Kindle and Kobo (KOReader)

E-readers running [KOReader](https://koreader.rocks) with the
[Tesserae plugin](https://github.com/dmellok/tesserae-koreader). The plugin
pairs with a claim code, decodes 16-level greyscale frames on the reader, and
sleeps between refreshes where KOReader exposes the hardware alarm. Kindles need
a jailbreak to run KOReader. Kobo does not.

| Panel | Resolution | Client | Status |
|---|---|---|---|
| Kindle Paperwhite 2 (jailbroken) | 758×1024 | [tesserae-koreader](https://github.com/dmellok/tesserae-koreader) | TBD |
| Kindle Paperwhite 3/4, Voyage, Basic 4 | 1072×1448 | [tesserae-koreader](https://github.com/dmellok/tesserae-koreader) | TBD |
| Kindle Paperwhite 5, Oasis 3, Scribe | 1236×1648, 1264×1680, 1860×2480 | [tesserae-koreader](https://github.com/dmellok/tesserae-koreader) | TBD |
| Kobo Clara HD, Libra 2, Sage, Aura | various | [tesserae-koreader](https://github.com/dmellok/tesserae-koreader) | TBD |

### TRMNL-compatible (HTTP pull)

Any client implementing the [TRMNL BYOS spec](https://help.trmnl.com/en/articles/12263392-connect-your-device-to-terminus-byos)
works against the `trmnl_png` renderer.

| Panel | Resolution | Client | Status |
|---|---|---|---|
| [TRMNL OG](https://shop.trmnl.com/products/trmnl) | 800×480 | TRMNL firmware | TBD via BYOS |
| [TRMNL X](https://shop.trmnl.com/products/trmnl-x) | 1872×1404 (10.3"), 16-level grey | TRMNL firmware | ✅ via BYOS |
| Amazon Kindle Paperwhite 2 (jailbroken) | 758×1024 | [KOReader trmnl-display plugin](https://github.com/koreader/koreader) (1-bit; see the KOReader section above for the Tesserae plugin) | ✅ |

### LCD and touch screens

Frames and TVs show a rendered dashboard as a picture. A touch screen
with [native support](install/control-panels.md) draws its own control panel.
This feature is experimental. The guide lists compatible firmware for LCD
screens and for the reTerminal E1003 and Sticky.

| Screen | Resolution | How it is driven | Status |
|---|---|---|---|
| ESP32-32E 2.8" touch board ("Cheap Yellow Display") | 320×240 | Native screen, [tesserae-device-firmware](https://github.com/dmellok/tesserae-device-firmware) | ✅ experimental |
| [Waveshare ESP32-S3-RLCD-4.2](https://www.waveshare.com/esp32-s3-rlcd-4.2.htm) (reflective LCD) | 400×300, mono | Rendered frames, [tesserae-device-firmware](https://github.com/dmellok/tesserae-device-firmware) | ✅ |
| Samsung The Frame | 3840×2160 | Rendered frames, through the TV's Art Mode | ✅ |
| Netgear Meural | 1080×1920 | Rendered frames, through Netgear's cloud or the local network | ✅ |

### Custom panels

For a screen with a compatible client, choose a custom panel size and set
the dimensions. See the [CircuitPython client discussion](https://github.com/dmellok/tesserae/discussions/24)
and [Install a client](https://docs.tesserae.ink/install/clients/).
