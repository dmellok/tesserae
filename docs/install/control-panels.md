# Control panels

A control panel is a page that a touch screen draws itself.
A dashboard reaches its screen as a picture rendered by the server.
A control panel reaches it as a scene instead: what goes where, and which value each part shows.
The server keeps those values up to date, and the screen draws them and takes touches itself.
So a tap answers at once, instead of after the server has rendered and sent a new picture.

!!! warning "Experimental"
    Control panels are new and still changing.
    The scene format may change between versions, and some boards have been tried on only one unit.
    Your dashboards are not affected: a screen goes back to them whenever you choose.

## What you need

1. Tesserae 0.517.0 or later. Several control panels on one screen need 0.518.0. The newest version is best,
   because control panels change with almost every release.
2. One of these touch screens, running the Tesserae firmware:

    | Board | Screen | Firmware |
    |---|---|---|
    | Seeed reTerminal E1003 | 10.3" e-paper, 16 greys, 1872x1404 | 1.69.0 or later |
    | Seeed reTerminal Sticky | e-paper, 4 greys, 480x800 | 1.69.0 or later |
    | Waveshare ESP32-S3-Touch-LCD-4 | 4" colour LCD, 480x480 | 1.71.0 or later |
    | Seeed reTerminal D1001 | 8" colour LCD, 1280x800 | 1.72.0 or later |

    All four are in the [browser flasher](https://tesserae.ink/flash) and take firmware updates over the air.
    The E1003 and Sticky run the same firmware for dashboards and control panels; the server tells each one which
    to show.

3. Turn on **Native screens** under **Settings → System → Features**. It is off by default.
   While it is off, no screen is told to draw a control panel and the editor is not offered.

Control panels need the renderer built into the Tesserae ESP32 firmware.
Other clients, such as the Pi client, the CircuitPython client, KOReader or a TRMNL, keep showing dashboards as before.
Some other touch devices, such as the M5Paper, are offered in the list of screens because they have touch, but their
firmware cannot draw a control panel. The editor says so when you open one for them.

### Notes for each board

- **Waveshare ESP32-S3-Touch-LCD-4 and reTerminal D1001:** these lit screens cannot show a dashboard as a picture
  of the whole screen. They show control panels only. To show a dashboard on one, put it in a control panel as a
  picture (see [Pictures](#pictures)).
- **Waveshare ESP32-S3-Touch-LCD-4:** a board on firmware 1.71.0 needs one flash over USB of a later build before it
  can take updates over the air. If it was paired before it had a kind of its own, remove it and pair it again, so
  the server knows its screen is lit and in colour.
- **reTerminal D1001:** a board flashed by hand before 1.72.0 needs one flash over USB of 1.72.0 or later before it
  takes updates over the air.
- **reTerminal Sticky:** later units, with the SSD2677 display controller, draw in black and white only.
- **E1003 and Sticky:** if the editor says the screen "cannot keep its page", flash it once over USB.
  It still works, but asks the server for its page on every wake, which shows as two full refreshes, and has nothing
  to show while the server is away.

## Make a control panel

1. Open **Dashboards** and choose **New dashboard**.
2. Under the layout, choose **Control panel**, and pick the screen it is for. The choice appears only while Native
   screens is on and at least one screen can take a control panel.
3. Choose **Create dashboard**. The control panel editor opens.

A device's own page also has a **Native screen** button that opens the editor, for touch screens.
A screen can have as many control panels as you like. Each one is listed under its screen on the Dashboards page,
where you can rename it, delete it, or show it.

## The editor

Open **Home Assistant** in Layers or **Home** on a phone to search by name or entity ID. Drag a result onto an empty grid cell
to place and bind a tile. You can also select a result to fill the first space that fits, or tap an
empty cell and choose **From Home Assistant**. A dimmable light gets a brightness control. A simple
on/off light gets a switch. Locks and alarms start as status displays.

- To change a binding, drop another entity onto the tile or choose its source in **Edit**.
  Check the replacement before confirming. **Stop using Home Assistant** disconnects the tile.
- Choose an area or device in **All entities**. Drag **Create page** onto the screen to preview the
  first page and see how many pages the group needs. Drop it to fit the controls to the screen.
  Click **Create page** for the standard grid. On an untouched panel the first room fills the blank
  starting page. Saved pages stay intact.
- With **All entities** selected and the search cleared, choose **Build home** to add pages by area.
  This skips hidden, unknown and unavailable entities. With automatic holds enabled, up to two
  readings can share a switch or lock’s detail window when the area and device match and the
  control is unambiguous. Undo removes the whole addition.
- Search by name, device or entity ID to narrow the selection. **Show hidden entities** includes
  common diagnostics, maintenance sensors and entities marked hidden by Home Assistant. Search also
  finds them. The page button counts all supported matches, including those below **Show more results**.
- Area and device grouping depend on Home Assistant's template API. If the connection lacks access,
  you can still search for individual entities and build a room manually.
- To add several controls at once, choose **New page → Room controls**. Select entities, search again
  to add more, then apply your selection. Undo reverses the whole addition.
- While dragging, the preview shows what will move. Under **Screen settings**, turn off
  **Auto-arrange tiles** to keep neighbours in place. Press Escape to cancel a move or resize.
- Shift-click to select several tiles. Move them together with the arrow keys. Right-click to copy,
  duplicate or delete the selection. Paste into free cells on another page with Cmd+V or Ctrl+V.
  The clipboard lasts until you leave the editor.
- Select a grid tile or a page and use the copy icon in the inspector or press Cmd+D or Ctrl+D.
  The copy starts with the same devices. Rebinding a copied tile leaves the original unchanged.
  Automatic long-press controls are rebuilt for the copy.
- On a small screen, use **Home**, **Add**, **Layers** and **Edit** along the bottom.
- Save your changes before switching on **Use on this screen**. If another editor saves a newer
  version, your draft stays open. Copy any changes you want to keep before reloading.

Use **Preview as** to check the same layout on another screen. The board presets change the
browser preview only. The first group restores the paired screen’s dimensions. On smaller
windows, open **More tools** to find this menu. New blank and room pages use the preview’s
dimensions to choose a grid. A room that needs more space continues on another page.
To adapt an existing page, choose **Screen settings → Fit to screen**. Extra tiles move to new
pages. Undo restores the original layout. The preview uses the target screen’s grayscale depth, including 16 levels on the E1003.

Hold a tile in **Try panel** or tap its bottom handle to open device details. On screens with the
updated renderer, the controls appear in a centered window. Tap the close button or outside the
window to dismiss it. Older firmware opens the same controls as a detail page. A custom hold or
an explicit choice to disable holds takes priority. A guarded tile requires its usual confirmation.

**Widget data** shows a Tesserae widget's values as numbers and text. **Dashboard** shows a dashboard
or a widget as a picture.

The parts you can drag onto a page come in two groups:

- **Show:** Value, Gauge, State, Chart, Graph, Weather, Clock, List, Printer, Picture, Text.
- **Control:** Switch, Light, Slider, Heating, Player, Keys, Choices, Button.

Along the top:

- **Simple** and **Expert.** Expert adds drawing a page freely, placing parts in pixels, value keys, and the scene
  itself as JSON.
- **Preview as** lets you choose a supported display or simulate a lit screen, 16 greys, four greys, black and white or six-colour paper.
- **Try panel** lets you tap and hold tiles to test their controls in the browser. The expand icon
  beside it opens **Full screen preview**. Tap the top-right collapse icon to return to the editor.
- **Screens** puts the same control panel on several screens.
- **Share** saves the control panel as a file (see [Share a control panel](#share-a-control-panel)).
- **Save and send** saves it and sends it to the screen.

The gear opens the **Screen** settings:

- Set columns and rows for the current page. Choose **Compact**, **Comfortable** or **Spacious**
  spacing. Room pages inherit the spacing of the grid you start from.
- **Auto-arrange tiles** moves neighbours when you resize into them and closes gaps after you remove
  a tile or drag it onto another page's thumbnail. The preview shows the proposed arrangement before
  you release. If the tiles cannot fit, the edit is refused. **Fill gaps** packs a page on demand.
  Auto-arrange starts on in Studio. The switch applies to the current editing session.
- **Look** offers **Studio**, **Soft** and **System 7**. New panels start in Studio with the dark theme.
  Studio keeps the cards neutral and uses colour on switches, sliders and readings.
  Custom palettes keep their colours and e-paper keeps its own inks. Older firmware falls back to Soft.
- **Wakes:** how often a sleeping e-paper screen wakes by itself. See [E-paper screens](#e-paper-screens).
- **Dims** and **At night**, for lit screens. See [Lit screens](#lit-screens).
- **How it hangs**, for lit screens: which way the screen is mounted. This belongs to the screen, so it applies to
  every control panel on it, and takes effect at once.
- **Buttons:** what the device's own buttons do. A long hold of the refresh button always opens Bluetooth setup.
- **A sent picture:** how long something sent from the Send page stays over the panel, and what touch puts it away.
- **Alerts:** a message shown over every page while something is on, such as the washing being done.
  **Add a doorbell** shows a camera over the whole screen while a doorbell or a person sensor is on.

## Show it on the screen

There are three ways to switch a screen between its dashboards and a control panel:

- In the editor, tick **Use on this screen**.
- On the Dashboards page, choose **Show on** *screen* under a control panel, or **Back to dashboards**.
- On the Dashboards page, open **Timetable** under a screen's control panels. Pick a time, the days, and what to
  show from then: one of its control panels or its dashboards. Days left clear mean every day. A choice you make by
  hand in between stands until the next time in the timetable.

The screen changes over at its next check-in. A tap wakes it sooner.
On a lit screen you can also choose between its control panels from its sheet (see [Lit screens](#lit-screens)).

### Send a picture or dashboard temporarily

In **Send**, choose a photo or a dashboard linked to the display. A control panel
shows it as a full-screen picture. **Hold for** sets how long it stays from the
screen's next check-in. Leave the time unset to use **A sent picture** in the
panel settings (one minute by default). Dismiss the picture to return to the
controls. Use **Back to dashboards** to switch to your regular lineup.

## Live values

Each part of a control panel shows a value from one of these:

- **Home Assistant:** an entity's state or one of its attributes. The server follows Home Assistant's event stream,
  so a change reaches the screen as soon as it happens.
- **To-do lists, calendars, forecasts and history** from Home Assistant.
- **Any Tesserae widget's data**, read again every 5 minutes by default (30 seconds at the least).
- **A public JSON address**, read again every 10 minutes by default (1 minute at the least).
- **Values the panel keeps itself**, which a button can set. The server keeps these while it runs; a restart of the
  server forgets them.

A value can be converted on the way, for example from watts to kilowatts.
After a touch that runs an action, the server reads the values again at once, so the result shows quickly.

## Touches

A tap or a hold can:

- Run a Home Assistant action, such as turning a light on or setting a temperature.
- Tick off an item on a to-do list.
- Set a value the panel keeps itself.
- Turn to another page, or open a detail page.
- Change a value on the screen alone, such as which tab is open.

The screen also has timers, time pickers, text and PIN entry, and a lock or a question before a touch goes through.
A lock and a question are there against a child's finger or a slip, not to keep anyone out: the code is kept in
the scene. Something that must stay secret, such as an alarm code, belongs in a PIN entry, which is checked by Home
Assistant.

The screen keeps its control panel in its own flash, so it comes up and turns pages without the server.
Home Assistant actions go from the screen to the server and on to Home Assistant, so they need both.
A switch shows its new state straight away, and the next value from Home Assistant confirms or corrects it.
An action that could not reach the server is not sent again, because the screen cannot tell whether it was done.

## Pictures

A control panel can show pictures where they suit:

- A Tesserae dashboard, or one widget, rendered by the server.
- An image address found in a widget's data.
- A media player's album cover, or a camera's picture, from Home Assistant.
- A picture from a web address.
- A picture you upload, up to 2 MB.

A dashboard, widget or camera picture is fetched again every 5 minutes by default, and an album cover whenever it
changes. Turn on **Opens to the whole screen on a tap** for a picture to let a tap show it large.

On a lit screen a camera can play live, at up to 30 pictures a second, from Home Assistant's camera stream.
Up to four cameras can play on one page. Choose **Sharp**, **Balanced** or **Smooth** to trade sharpness for speed.
On e-paper a camera is a still picture, fetched again once a minute.

## E-paper screens

An e-paper screen sleeps between wakes to save its battery, and a tap or a button wakes it at once.
How often it wakes by itself is set by **Wakes**:

| Wakes | Wakes by itself |
|---|---|
| Auto, with no clock on the panel | every 15 minutes |
| Auto, with a clock, or the System 7 look | every minute |
| A time you choose | every minute up to every 3 hours |

It stays awake while **Stay awake** is on in its device settings, and while it is on USB power, on a board whose
charger reports it.

On e-paper:

- The updated E1003 renderer uses GC16 for the first frame and for changed areas. The preview shows
  the settled picture. Optional fast touch feedback may briefly show fewer tones. The Sticky can
  fall back to black and white on controllers with limited partial refresh.
- In Expert mode, colours accept `#RGB`, `#RRGGBB` and theme names. The E1003 rounds to 16 greys
  after blending. Use `#000000`, `#111111`, …, `#FFFFFF` for exact levels. Install the matching firmware
  before using the new ellipse, part styles or disabled states. Earlier versions ignore unfamiliar fields.
- Nothing moves: pages do not slide, and parts that animate on a lit screen stand still.
- A sleeping screen shows times as they were when it last woke, and an alarm does not ring while it sleeps.
- The screen does not dim.

## Lit screens

A lit screen never sleeps. Instead it can dim:

- **Dims:** after 30 seconds, a minute, 5 minutes or 15 minutes untouched, or never. A touch wakes it without doing
  anything else.
- **At night,** between 22:00 and 07:00: as by day, dimmer, or dark until touched.

Pull down from the top edge of the screen for its **sheet**. It has:

- The screen's control panels, to choose which one is up.
- How bright the screen is. The server remembers it.
- How firm a touch must be (Light, Normal or Firm), and whether to show where it is touched.
- The screen's network and firmware.
- A **Restart** key. Tap it twice to restart the screen.

## Share a control panel

**Share** in the editor saves a control panel as a file to send to somebody or post.
The editor replaces Home Assistant bindings with stand-ins. Review the file before sharing it.
Names, labels, custom text, codes and action data can still contain private details.
Pictures you uploaded for it are left out unless you tick the box to include them.
**Show a code to scan** gives a link to the file that works on the same network for an hour, without a login.

To use a file somebody shared, open **Share** on your own screen's control panel and choose the file.
It becomes a new control panel on that screen, and you pick which of your own things takes the place of each
stand-in.

## Build one with an AI agent

An AI agent connected to Tesserae over MCP can read, write and preview control panels, and the editor shows its
changes as it saves them. Several control panels on one screen need the bridge `tesserae-mcp` 0.23.0 or later.
See [Build dashboards with AI (MCP)](../dev/mcp.md) and [MCP servers](../dev/mcp-servers.md).

## Limits

- A control panel saved from the editor can be up to 256 KB.
- The fonts cover Latin, Latin-1 and Latin Extended-A, and some symbols. Other scripts, such as Greek, Cyrillic,
  Hebrew or Chinese, do not show.
- A timer does not outlast a restart of the screen.
- Each screen that is showing a control panel keeps one connection to the server open.

## For developers

How a screen fetches its scene, the stream of values and the actions it sends are in the
[client protocol spec](../dev/client-protocol.md#native-screens-experimental).
The scene format itself is in [the renderer's SCENE.md](https://github.com/dmellok/tesserae-native/blob/main/docs/SCENE.md).
