# Samsung EM32DX

The EM32DX is Samsung's 32 inch colour e-paper sign: an E Ink Spectra 6 panel
at 2560 × 1440, with Tizen 8.0 and a 4600 mAh battery. It hangs in portrait on
the wall.

The [tesserae.em32dx](https://github.com/partridgeworks/tesserae.em32dx) client
by [@partridgeworks](https://github.com/partridgeworks) is a signed Tizen app. It
runs on the panel and pulls frames from Tesserae over the REST device API.

## Why a client app

Samsung's own tools and the MDC integrations push pictures while the panel waits
on the network. That keeps its Wi-Fi on, and the battery lasts about two days.
The EM32DX can't be woken over the network from full sleep.

The client sets the panel's own wake-up alarm instead, through Samsung's E-Paper
API, and sleeps with Wi-Fi off between wakes. Each wake costs about 1 % of the
battery, so two updates a day last an estimated 4 to 7 weeks.

## What you need

- A free Samsung account.
- Tizen Studio with Samsung's TV extensions and certificate extension.
- A Samsung TV certificate at **Partner** level for your panel's DUID.
  Certificate Manager offers Partner to an ordinary account, and Samsung issues
  it for that one panel.
- A machine on your network to host the app's install files.

The [client's README](https://github.com/partridgeworks/tesserae.em32dx#setup)
covers every step: Developer Mode, reading the DUID, the certificate, building,
installing and pairing.

## Set up in Tesserae

1. Install the app through the panel's **Custom** content source, as the README describes.
2. Set the panel's own orientation to **Landscape** in Samsung's E-Paper app.
   The client registers with rotation 270, and Tesserae turns the portrait page onto the panel.
3. The panel appears under **Settings → Devices → Discovered**. Register it as **Samsung EM32DX**.
4. Assign a page or lineup.

## Display and sleep settings

| Property | Value |
|---|---|
| Resolution | 1440 × 2560 portrait (2560 × 1440 native) |
| Colours | Spectra 6 (`spectra_6`) |
| Renderer | `circuitpython_png`, a full-colour or indexed PNG painted 1:1 |
| Device kind | `samsung_em32dx` |
| Wake | The panel's own alarm, up to one week ahead; full sleep below 5 minutes is not possible |
| Cost per wake | About 1 % of the battery, whether or not the picture changed |

Each wake is a cold boot, and the panel is awake for 3 to 4 minutes.
So set **Wake every** long, up to 24 hours, and let lineup pushes bring the next wake forward.
Turn on JIT rendering in the lineup, 60 seconds ahead: a frame for this panel takes about 17 seconds to render.

Press the power button once to wake the panel for an ad-hoc update. Send the page first, then press.

## Choose where dithering happens

On the device page, go to **Display → Rendering → Dithering**. Save your
choice and send the same image again to compare it on the panel.

- **Samsung Native** sends a full-colour PNG (`rgb24`). The display converts it
  to its six inks. This is the default for newly registered EM32DX displays.
- **Tesserae** converts the image to six colours before sending it. Open
  **Calibrate → Tone & dither** to choose the dither mode. **None** still
  maps each pixel to its nearest ink colour.

Existing displays keep their settings. Samsung Native hides the dither
mode selector and remembers your choice for when you switch back.
Contrast and saturation apply in both modes.

## Adjust pale photos

On the EM32DX device page, open **Calibration → Tone & dither**. Choose
**Vivid photo** to start with 1.5× saturation and 1.1× contrast. Adjust
the sliders, save and send the same photo again. The settings apply to
all images sent to this display, including dashboards.

**Neutral** returns both sliders to 1.0. Neither preset changes dithering.
With Tesserae dithering, use Floyd-Steinberg for gradients. If fine dots are distracting, try
**None** on the same image and check for bands in skies and skin tones.

## Field notes

The client's [technical notes](https://github.com/partridgeworks/tesserae.em32dx/blob/main/docs/TECH-DETAILS.md)
cover the panel in depth:
- the E-Paper API calls that work and fail;
- the launcher;
- the deep-sleep traps;
- battery measurements;
- sources.

The client builds on the findings of [artRybka/Frame](https://github.com/artRybka/Frame/tree/main).
