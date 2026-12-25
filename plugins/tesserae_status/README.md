# tesserae_status

Dashboard status strip. Left identity (leading icon + dashboard name),
right-hand row of ambient info chips. Built to the converged design
handoff (`design_handoff_status_widget/`, round 5): pixel values,
icon choices, and spacing are the source of truth.

## Placement modes

- **Bar** — thin horizontal strip. Sits at the top or bottom of a
  dashboard. Chips render on the right; overflow is clipped rather
  than wrapped. ``bar_height`` picks how tall: ``normal`` (48 px, the
  default), ``compact`` (36 px) or ``slim`` (24 px), for panels where
  48 px is a large share of the screen. On a dashboard's own status
  bar (the Layout switch) the cell is resized to match and the cells
  under it take up the difference; a panel too short for the 48 px bar
  is given the tallest one that leaves 100 px for the dashboard.
  ``orientation: vertical`` turns the bar into a column (#639): each
  chip is an icon over its value, upright, and the title runs down the
  column (rotated for Latin text, upright for scripts written top to
  bottom). ``bar_width`` picks how wide: ``normal`` (72 px),
  ``compact`` (56 px) or ``slim`` (40 px). On a dashboard's own status
  bar the cell moves to the ``bar_side`` picked (``left`` or
  ``right``) at full panel height and the other cells take the width
  that is left; a change that would leave them under 100 px is
  refused. A column never draws half a thing. Measured in the browser
  once the fonts are in: a value wider than the column is dropped and
  its icon stands alone, and when the stack is taller than the cell
  the title goes first, then the leading icon, then chips from the
  end.
  ``overlay`` draws the dashboard's own status bar over the other
  cells instead of beside them (#639): they are fitted to the whole
  panel, and the bar shrinks to a plate around its contents, in the
  top right corner of the panel, or at the top of its side when
  vertical. The plate is the solid ``panelBg`` with a rule in the text
  colour on the edges that face the dashboard: no translucency and no
  gradient, so it reads over any image and survives a 1-bit panel. The
  stored layout keeps the bar and the cells side by side; only the
  render differs (``app.panel.fit_cells_to_panel``, ``strip_overlay``).
  The option does nothing for a status widget placed in a cell by hand
  beyond drawing it as a plate.
- **Block** — resizable rectangular cell (400×160 is the reference
  size); chips wrap onto multiple rows.

## Chip modes

Three modes drive two booleans, ``showIcon`` and ``showText``. The
identity on the left follows them like any chip:

| Mode | Icons | Text | Leading icon | Title |
|---|---|---|---|---|
| ``icon-text`` (default) | shown | shown | shown (if enabled) | shown |
| ``icon-only`` | shown | hidden | shown (if enabled) | hidden |
| ``text-only`` | hidden | shown | force-hidden | shown |

``show_identity`` off drops the leading icon and the title in every
mode, leaving the whole strip to the chips.

Update signal per mode:

- ``icon-text``: icon + badge dot + value + accent update sub
  (e.g. "→ .18").
- ``icon-only``: icon + badge dot only (the dot is the signal).
- ``text-only``: value + accent update sub, no icon or dot.

Colour is never the only signal, so a 1-bit render still reads the
update.

## Chips

Always-on ambient stats (in order): **time, environment, battery,
wifi, broker**. The environment cluster contains temperature and/or
humidity when the target panel publishes those fields. Update chips
(**app version, panel firmware**) appear only when an update is
pending.

Chip data comes from Tesserae's device heartbeats: battery from
``battery_pct``, Wi-Fi label from ``rssi`` (Excellent / Good / Fair /
Weak buckets), temperature from ``temperature_c``, and relative
humidity from ``humidity_pct``. Temperature remains canonical Celsius
telemetry on the server; the widget's metric / imperial option only
changes its presentation. Broker presence comes from the MQTT
configuration, and firmware aggregate state comes from the in-process
``firmware_check`` cache.

Per-device pushes read all panel telemetry from the render's target
device. Editor previews and virtual-panel renders have no target, so
the environment cluster uses the most recent single sensor-bearing
heartbeat instead of averaging or combining values across panels.

## Auto-contrast

The widget owns its own colour scheme. Set a freeform ``panelBg`` hex
and the widget computes relative luminance to pick foreground:

- Background luminance > 0.42 → ink foreground (``#1B1A16``), red
  accent ``#C24F2C``.
- Background luminance ≤ 0.42 → paper foreground (``#FCFBF7``), red
  accent ``#E0663F``.

No separate light/dark toggle: picking a light or dark colour is the
theme.

## Rendering constraints

- All rules ≥ 2 px (outer border/rule 3 px, 2 px under a compact or
  slim bar; badge ring 2 px).
- No gradients, no CSS transitions, no subtle greyscale.
- Only two ink values per render (fg and bg); update accent is the
  only additional colour.
- Space Grotesk 600/700 preferred; falls back to the theme font.

## Network calls

The only outbound call this widget makes is on the *app-version
update indicator*, and only when ``check_for_updates`` is enabled.
When on, the widget fetches
``https://api.tesserae.ink/version/latest`` with three query params:

- ``channel=stable``
- ``current=<running Tesserae version>``
- ``install=<widget-scoped install id>``

The install id is a SHA-256 derivation of the Tesserae install's
random UUID mixed with the widget's plugin id, so aggregate install
counts can dedupe across days without correlating with any other
widget's identity. Regenerating the install identifier in
**Settings → System** resets it. No IP address, User-Agent, or PII is
stored on the api.tesserae.ink side beyond a coarse country code
derived from the request IP. See
[the privacy page](https://tesserae.ink/privacy/) for the full
disclosure.

The *firmware updates* chip reads Tesserae's in-process firmware
cache, so this widget makes no additional network calls for it. On a
display it is about that display alone; the editor preview counts every
registered display.
