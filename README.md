<p align="center">
  <a name="tesserae"></a>
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/brand/wordmark.svg">
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/brand/wordmark-on-dark.svg">
    <img src="docs/assets/brand/wordmark.svg" alt="Tesserae Server" width="336">
  </picture>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-AGPL--3.0-201f1c?style=flat-square&labelColor=464540" alt="AGPL-3.0 licence"></a>
  <a href="https://github.com/dmellok/tesserae/releases/latest"><img src="https://img.shields.io/github/v/release/dmellok/tesserae?style=flat-square&color=201f1c&labelColor=464540" alt="Latest release"></a>
  <a href="https://github.com/sponsors/dmellok"><img src="https://img.shields.io/badge/Sponsor-bb392d?style=flat-square" alt="Sponsor"></a>
</p>

<p align="center">
  <a href="docs/screenshots/hero-family.jpg"><img src="docs/screenshots/hero-family.jpg" width="900" alt="Five e-ink displays on a dresser showing the forecast, appointments and home sensors, with a black cat peeking round the frames"></a>
</p>

<p align="center"><strong>Tesserae runs e-ink frames, dashboards and LCD touch controls from one open-source server you host.</strong></p>
<p align="center">Fund test panels and hosting through <a href="https://github.com/sponsors/dmellok">GitHub Sponsors</a> or <a href="https://ko-fi.com/dmellok">Ko-fi</a>.</p>

<p align="center"><a href="#quick-start">Start here</a> · <a href="#dashboard-gallery">See examples</a> · <a href="#supported-hardware">Hardware</a> · <a href="https://docs.tesserae.ink/">Docs</a></p>
<br>
<h3 align="center">Photos and art on colour e-ink</h3>

<p align="center">
  <a href="docs/screenshots/tour/coast.jpg"><img src="docs/screenshots/tour/coast.jpg" width="49%" alt="Full-colour gallery view of a surfer walking along a beach with a red board"></a>
  <a href="docs/screenshots/tour/cranes.jpg"><img src="docs/screenshots/tour/cranes.jpg" width="49%" alt="Full-colour gallery view of two cranes flying over waves at sunset"></a>
</p>

<p align="center">Rotate a folder of photos or connect an album from the <a href="https://tesserae.ink/catalog/">community catalog</a>.<br>For Spectra 6, Tesserae dithers each image using the panel’s <a href="https://github.com/paperlesspaper/epdoptimize">measured colours</a>.</p>
<br>
<a name="dashboard-gallery"></a>
<h3 align="center">Dashboard gallery</h3>

<p align="center">
  <a href="docs/screenshots/tour/ink-demo-week.jpg"><img src="docs/screenshots/tour/ink-demo-week.jpg" width="32%" alt="Family week with a seven-day diary and a geometric sunrise"></a>
  <a href="docs/screenshots/tour/ink-demo-morning.jpg"><img src="docs/screenshots/tour/ink-demo-morning.jpg" width="32%" alt="Alpine morning with the time, forecast and appointments above a mountain print"></a>
  <a href="docs/screenshots/tour/ink-demo-coast.jpg"><img src="docs/screenshots/tour/ink-demo-coast.jpg" width="32%" alt="Weekend away with a beach scene and a day’s itinerary"></a>
  <br>
  <a href="docs/screenshots/tour/ink-demo-commute.jpg"><img src="docs/screenshots/tour/ink-demo-commute.jpg" width="32%" alt="Morning commute with a train route, departures and calendar"></a>
  <a href="docs/screenshots/tour/ink-demo-tides.jpg"><img src="docs/screenshots/tour/ink-demo-tides.jpg" width="32%" alt="Point Lonsdale tide chart with wind and swell readings"></a>
  <a href="docs/screenshots/tour/ink-demo-server-room.jpg"><img src="docs/screenshots/tour/ink-demo-server-room.jpg" width="32%" alt="Server room with resource use, network graph and backup status"></a>
</p>

<p align="center">Build a dashboard in your browser and send it to every screen in the house.<br>Open <strong>Dashboards → Import</strong> to try the <a href="docs/examples/tesserae-samples.json">calendars</a> or <a href="docs/examples/mcp-dashboards.json">commute, tides and server room</a> with sample data.</p>
<br>
<h3 align="center">Touch controls</h3>

<p align="center">
  <a href="docs/screenshots/tour/vinyl.png"><img src="docs/screenshots/tour/vinyl.png" width="49%" alt="Listening room with a record, waveform and playback controls"></a>
  <a href="docs/screenshots/tour/studio.png"><img src="docs/screenshots/tour/studio.png" width="49%" alt="Studio lights with daylight, dusk and moonlight scenes"></a>
</p>

<p align="center">Tap to pause a track or change the lighting.<br>Compatible LCDs draw these <a href="https://docs.tesserae.ink/install/control-panels/">experimental controls</a> on the device (sample data shown).</p>
<br>
<h3 align="center">Sketch a dashboard</h3>

<p align="center">On edge, open <strong>Dashboards → Sketch</strong> and type <em>Weather, clock and agenda</em>.<br>Try a larger clock, change the display size or undo an edit before you save.</p>

<p align="center">
  <a href="docs/dashboards/sketch.md"><img src="docs/screenshots/tour/sketch.png" width="900" alt="Sketch with a sample weather report, clock and agenda, ready to make the clock larger and add sunrise"></a>
</p>

<p align="center"><a href="docs/dashboards/sketch.md">Local keywords</a> work without an AI account. For free-form requests, choose a Home Assistant AI Task.</p>
<br>
<h3 align="center">Build with MCP</h3>

<p align="center"><em>“Show me the weather. Put the sun above the hills.”</em></p>

<p align="center">
  <a href="docs/screenshots/tour/daylight.png"><img src="docs/screenshots/tour/daylight.png" width="900" alt="Daylight dashboard showing Melbourne at 19 degrees, partly cloudy, with the sun between sunrise at 07:12 and sunset at 17:38"></a>
</p>

<p align="center">With <a href="https://docs.tesserae.ink/dev/mcp/">Tesserae’s MCP server</a>, an AI agent can design, preview and save dashboards and control panels.<br><a href="docs/examples/daylight.json">Daylight</a> uses the same sample data as the weather widget below.</p>

<h3 align="center">Widget gallery</h3>

<p align="center">
  <img src="docs/screenshots/widgets/clock_analog.png" width="32%" alt="Analogue clock with a date window and moon phase">
  <img src="docs/screenshots/tour/weather.png" width="32%" alt="Weather, Now showing Melbourne at 19 degrees with sunrise at 07:12 and sunset at 17:38">
  <img src="docs/screenshots/widgets/ha_energy.png" width="32%" alt="Solar energy flowing to the house, battery and grid">
</p>

<p align="center">Browse the <a href="https://docs.tesserae.ink/widgets/gallery/">widget gallery</a> to find data sources for MCP dashboards.<br>An agent can place a whole widget or design around fields like temperature, sunrise and sunset.</p>
<br>
<h3 align="center">Inside the server</h3>

<p align="center">
  <picture><source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/tour/canvas-dark.jpg">
    <img src="docs/screenshots/tour/canvas-light.jpg" width="49%" alt="Canvas editor showing the Family week layout, its layer and page settings"></picture>
  <picture><source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/tour/library-dark.jpg">
    <img src="docs/screenshots/tour/library-light.jpg" width="49%" alt="Dashboard library with all six imported examples and controls to edit or send them"></picture>
</p>

<p align="center">Arrange widgets on a grid or a freeform canvas.<br>Send a dashboard now or schedule a rotation with Lineups.</p>

<br>

## Quick start

### Home Assistant add-on

In **Settings → Apps → App store → ⋮ → Repositories**, add `https://github.com/dmellok/homeassistant-tesserae-addon`.
Install **Tesserae**, choose **Start**, then **Open Web UI**. [Home Assistant guide](https://docs.tesserae.ink/install/home-assistant/)

### Docker

```sh
mkdir ~/tesserae && cd ~/tesserae
curl -fsSLO https://raw.githubusercontent.com/dmellok/tesserae/main/docker-compose.yml
docker compose up -d
```

Open <http://localhost:8765> on the server or use its address on your network. Set your password and follow the wizard. [Docker guide](https://docs.tesserae.ink/install/docker/)

**Send your first frame.** Follow the [quickstart for your display](https://docs.tesserae.ink/quickstart/) to connect it. In the wizard, choose **Create a starter dashboard**, then **Push to panel** to show a clock.

<details>
<summary>Other ways to run Tesserae</summary>

[Proxmox VE](https://docs.tesserae.ink/install/lxc/#proxmox-ve-helper-script) · [LXC / MicroCloud](https://docs.tesserae.ink/install/lxc/) · [macOS, Linux, Pi or Windows](https://docs.tesserae.ink/install/server/) · [Manual install](https://docs.tesserae.ink/install/server/#manual-install) · [Tesserae Cloud](https://cloud.tesserae.ink/) (separate hosted service)

</details>

## Supported hardware

[Find your model](docs/compatibility.md#supported-hardware) · [Tested on real hardware](https://docs.tesserae.ink/compatibility/#whats-been-tested-on-real-hardware) · [See the display rack](docs/screenshots/hero-rack.jpg)

<details>
<summary>Browse by maker</summary>

| Maker | Displays |
|---|---|
| <a name="seeed-studio"></a>[Seeed Studio](docs/compatibility.md#seeed-studio-models) | reTerminal E-Series, Sticky, XIAO ePaper, OpenDisplay kits and D1001 touch LCD |
| <a name="pimoroni-inky"></a>[Pimoroni](docs/compatibility.md#pimoroni-inky) | Inky Impression, Frame, pHAT, wHAT and Badger |
| <a name="waveshare"></a>[Waveshare](docs/compatibility.md#waveshare-models) | Spectra 6, PhotoPainter, mono e-paper, reflective LCD and [touch LCD](docs/install/control-panels.md) |
| <a name="m5stack"></a>[M5Stack](docs/compatibility.md#m5stack-models) | M5Paper, PaperS3 and PaperMono |
| <a name="trmnl-compatible-http-pull"></a>[TRMNL](docs/compatibility.md#trmnl-compatible-http-pull) | OG and X via BYOS |
| <a name="xteink-e-readers"></a>[Xteink](docs/compatibility.md#xteink-e-readers) | X3 and X4 family with CrossInk |
| <a name="kindle-and-kobo-koreader"></a>[Amazon](docs/compatibility.md#kindle-and-kobo-koreader) | Jailbroken Kindle with KOReader |
| [Kobo](docs/compatibility.md#kindle-and-kobo-koreader) | KOReader without a jailbreak |
| [reMarkable](docs/compatibility.md#community-clients) | 1, 2 and Paper Pro |
| [Soldered](docs/compatibility.md#community-clients) | Inkplate 10, 6COLOR and 13SPECTRA |
| [PicPak](docs/compatibility.md#community-clients) | 4.2-inch four-colour frame |
| [ZecTrix](docs/compatibility.md#community-clients) | NOTE4C Devkit |
| [Fraimic](docs/quickstart/fraimic.md) | Standard and Large Canvas |
| <a name="lcd-and-touch-screens"></a>[Samsung](docs/compatibility.md#lcd-and-touch-screens) | The Frame in Art Mode |
| [Netgear](docs/compatibility.md#lcd-and-touch-screens) | Meural |

</details>

<a name="custom-panels"></a>[More models](https://docs.tesserae.ink/compatibility/) · [Browser flasher](https://tesserae.ink/flash) · [Install a client](https://docs.tesserae.ink/install/clients/) · [Report a panel](https://github.com/dmellok/tesserae/issues/new?template=hardware_compat.yml)

## Support the project

Sponsorship covers hosting, test hardware and my time as maintainer. It helps keep Tesserae independent of any one manufacturer.

| Monthly | One-time | What it helps pay for |
|---|---|---|
| $5 Home | | Hosting |
| $10 Panel tester | $25 Test kit | E-ink panels for compatibility tests |
| $25 Workbench | $50 Bench time | Reproducing bugs, testing boards and documenting setup |
| $50 Workplace | | Maintenance for people who use Tesserae at work |
| $100 Hardware partner | | Test boards and time to add support |

[Sponsor on GitHub](https://github.com/sponsors/dmellok) for monthly or one-time tiers. [Support on Ko-fi](https://ko-fi.com/dmellok) with a membership or a tip.

**Companies and hardware makers** can sponsor [support for a board](https://docs.tesserae.ink/dev/adding-hardware/) or arrange to send test hardware. [Email me about a contract](mailto:dmellok@icloud.com?subject=Contract%20work%20enquiry)

**Thanks to our sponsors** for helping me test changes on real screens and keep the server free to self-host.

<a name="status"></a>

## Community

[Discussions](https://github.com/dmellok/tesserae/discussions) · [Contributing](.github/CONTRIBUTING.md) · [Good first issues](https://github.com/dmellok/tesserae/labels/good%20first%20issue) · [Codespaces](https://codespaces.new/dmellok/tesserae?quickstart=1) · [CI](https://github.com/dmellok/tesserae/actions/workflows/ci.yml) · [Changelog](CHANGELOG.md) · [Security](.github/SECURITY.md) · [Code of conduct](.github/CODE_OF_CONDUCT.md)

<a name="how-it-works"></a><a name="design-decisions"></a>
<details>
<summary>How it works and developer links</summary>

E-ink clients fetch a frame rendered in Chromium and converted to the panel’s colours. Battery clients can skip unchanged frames. Native screens use [tesserae-native](https://github.com/dmellok/tesserae-native) to draw the same scene on the device and in the browser.

[Build a widget](https://docs.tesserae.ink/dev/writing-a-widget/) · [Community guide](https://docs.tesserae.ink/howtos/transit-board-embed/) · [Architecture](https://docs.tesserae.ink/dev/architecture/) · [Plugins](plugins/) · [Renderers](renderers/) · [Transports](transports/) · [Devices](devices/) · [Firmware](https://github.com/dmellok/tesserae-device-firmware)

[Community widgets](https://github.com/dmellok/tesserae-widgets) run in the server process. Read the [threat model](https://docs.tesserae.ink/dev/publishing-a-widget/) before installing them.

[Model Context Protocol](https://modelcontextprotocol.io) · [Current bridge](packages/tesserae-mcp/) · [Archived bridge](https://github.com/dmellok/tesserae-mcp)

</details>

### Privacy

The self-hosted app needs no account and has no third-party analytics. Update checks, anonymous install counts and the daily aggregate heartbeat to `api.tesserae.ink` are **off by default**. Opt in during setup or under **Settings → System → Online features**. No personal data or IP addresses are stored. Device diagnostics stay local. [Privacy details](https://docs.tesserae.ink/privacy/)

<a name="license"></a><a name="credits"></a><a name="why-agpl"></a>

### Licence and credits

[AGPL-3.0-or-later](LICENSE) · [Credits](https://docs.tesserae.ink/credits/) · [Notices](NOTICES.md) · [Project origins](https://github.com/dmellok/inky-dash) · [The name](https://en.wikipedia.org/wiki/Tessera)
