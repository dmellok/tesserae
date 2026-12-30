"""Native screens: the scene format, as an agent is told it.

Served to MCP clients by ``native_scene_guide``. The renderer's own reference
is ``docs/SCENE.md`` in tesserae-native; this is the same contract with the
server's side of it (sources and actions) written in.
"""

GUIDE = """\
A NATIVE SCREEN draws its own page on the device (LVGL), from one JSON document: the scene.
A tap answers at once. There is no HTML or CSS: you compose from the nodes below.

DOCUMENT
  {"scene": 0, "pages": [...], "data": {...}, "sources": {...}, "actions": {...},
   "orientation": "portrait"?, "look": "soft"|"os7"|"studio", "theme": "dark"|"light", "palette": {...}?,
   "scale": 1, "pad": 16, "icons": "bold"|"regular"}
  "dots": false leaves out the row of page dots and "slide": false makes a page change a cut (no
  slide, no rise): use both for a scene with a tab bar of its own, where a tab is a box with
  "opens": "<page id>". A cut also suits a small lit screen, which draws a slide in a few jerks.
  A page: {"id", "title"?, "root": node, "detail": true?, "background": "<picture key>"?}
  Sizes are design pixels: one is a glass pixel on a glass 480 on its short side.
  Check list_devices().native or get_native_scene().capabilities first. grayscale_levels,
  bits_per_pixel, palette, preview, drawing_primitives, colour_formats and (on E1003) refresh_modes
  describe the target. Check firmware separately. Older builds may lack new primitives.
  "light", "touch" and "touch_ring" are the server's: what a hand set on the screen's own sheet
  (pulled down from the top edge of a lit glass). Leave them out of a scene you write.

BATTERY
  A sleeping screen wakes every 15 minutes to read new values (every minute if the scene has a
  clock on it or the os7 look, whose menu bar shows the time), and at once on a tap. "wake_every": <seconds> on the document sets it: 60 for a
  page that must stay current, 3600 for one that is only tapped. Each wake costs battery.

LAYOUT NODES
  grid   cols, rows, gap, children. A child carries "at": [col, row] and "span": [cols, rows].
  row / col   gap, align, cross, children. A child may carry "grow".
  card   label, icon, gap, align, cross, children. A plain card around other nodes.
  align (along the flow): start center end between around evenly. cross: start center end.

PARTS (lay these out yourself inside a card, a row or a col: any layout is a scene change)
  text   "tabular": true aligns digits. On two and six inks the type prints with solid edges.
         Free drawing colours include "parchment" (cream, white on paper) and "ink" (brown, black
         on paper). A node's "paper": {"color": "#FFFFFF"} replaces that colour on every paper glass.
  image  With "frame": false, "cutout": "black" lifts the matching ground. Use the same "over"
         on the widget picture source. Also "white" or "parchment". Edges use that ground.
  text   text | bind, style (caption label body strong title number hero), muted, align (left center right)
         A time counted on the glass (firmware with a renderer newer than 63d3638; an older one
         leaves these keys out). The key holds a time: unix seconds (a number or a string of digits)
         or ISO 8601. ISO with a zone ("Z", "+11:00") is exact; without one it is the device's local
         time; a date alone is local midnight. Missing, null or not a time: the node's "text" as is.
         "until": key   whole minutes, rounded down: "14 min"; from 60 "1 h 20 min", "2 h" on the
                        hour (no days: "25 h 3 min"); at 0 or past, "Now" ("now": "Due" says another word)
         "since": key   "3 min ago", "1 h 5 min ago"; under a minute or in the future "just now" ("now")
                        Both: "unit" stands for " min" ("unit": "m" gives "14m", "1 h 20m"; " ago" stays).
         "clock_of": key + "format"   the time of day, "H:mm" by default. Tokens HH H h mm a ddd D MMM;
                        anything else is written as is (no [ ] escapes), but a letter is read as a token even in a word
                        ("Due" would turn its D into the day): put words in "prefix" or a text of their own.
         "prefix" goes before the minutes or the time, never before "Now" or "just now". They take
         "$" paths in an each ("until": "$.estimated"). Each is written again when its value changes and,
         while awake, as each minute turns, lit and paper (paper prints only when the text changed). They
         do not wake a sleeping paper screen: it redraws them at its next "wake_every" or on a tap (set
         "wake_every": 60 to count down each minute while asleep, at the cost of battery). Bind the raw
         time (ISO with a zone, or epoch), not one a "convert" made into "H:mm".
  icon   icon, size, muted
  key    icon, size, action; with bind + icon_on it shows icon_on while the value is on or "playing"
  bar    bind, min, max, size, color, track; with action (+ step) it can be dragged and sends the number.
         Its ends are always round (square in the os7 look): "radius" does nothing on a bar.
         "ends": "square" squares them on a renderer newer than 6971397.
         "thumb": {"w": 12, "h": 12, + a box's look: fill, fill_to, grad, border, border_width,
         radius, shadow} draws a thumb where the value is (renderer newer than b47a10b; an older
         one draws the bar without it). w and h are its size as it lies on the glass, and it may
         be wider than the bar. The fill ends under its middle; give the bar a "color" equal to
         its "track" for a thumb on a plain groove.
         In a free box, given more height than width, it stands up and fills from the foot: a fader.
         With "of" it goes on by itself, for how far a record has played: bind is the seconds it stood at
         when read, "of" a key holding the whole, "since" a key holding when it was read and "running" a
         key that is on while it goes on. The screen counts the seconds in between (paper shows the last word):
           sources {"pos": {"ha": "media_player.x", "attribute": "media_position"},
                    "length": {"ha": "media_player.x", "attribute": "media_duration"},
                    "pos_at": {"ha": "media_player.x", "attribute": "media_position_updated_at"},
                    "playing": {"ha": "media_player.x", "on_state": "playing"}}
           {"type": "bar", "bind": "pos", "of": "length", "since": "pos_at", "running": "playing"}
         "times": true on such a bar writes elapsed / total under it: leave an 8 px gap and one
         caption line of room in its parent.
         On a level bar (no "of") with an action, on a renderer newer than dec5edd:
         "preview": true makes numeric text bound to the same key follow the finger on a lit
         screen; the action is still sent once, on release. "power_key": "<value key>" names a
         separate switch: while it is off the bar rests at min and keeps its level for when the
         switch comes back on.
           {"type": "bar", "bind": "speed", "action": "speed.set", "preview": true, "power_key": "fan"}
  space  takes the room that is left

FREE DRAWING (a fully custom interface: a cassette player, a hi-fi, a console; nothing built in shows)
  Set "pad": 0 on the document and make the page's root a box.
  box    children, pad, clip, layout ("free" default | "row" | "col"), and a look:
         fill, fill_to + grad ("v"|"h"), fill_opa, fill_to_opa (with fill_to and a "v"|"h" grad: the
         opacity goes from fill_opa to this along the way; one box shades a picture, never a stack of
         faint boxes), border + border_width, radius (number | "full"),
         color (text and icons inside), shadow (a colour) + shadow_x, shadow_y, shadow_blur, shadow_opa.
         A circle is a box with radius "full". With "action" (and optional "value") it is a key;
         with an action and no fill it is an invisible place to tap over a picture.
         "down": {look...} while pressed, "on": {look...} while "bind" is on (or equals "is");
         both take "move": [x, y] so a key travels. Give the box "color" and leave it off the icon
         inside, so the icon follows the box's state.
  ellipse  x, y, w, h, fill, border, border_width, fill_opa, border_opa, action, bind, toggle, on, down.
           Equal sides make a circle. The touch region is the enclosing rectangle.
  line   points [[x, y], ...], width, color, rounded, line_opa
  text and icon take color and text_opa. All *_opa values are percentages.
  button takes fill, border, border_width, radius, color and down. A custom button can be a box.
  toggle takes track_style and thumb_style, each a box paint with optional "on" paint.
  slider and bar take track_style and fill_style. A bar without action shows progress.
  box, ellipse, button, toggle and bar take disabled (boolean) or disabled_bind (a value key)
  and disabled_style (paint). A disabled touch region does not send its action.
  arc    start, end (degrees, 0 = right, clockwise), width, color, rounded, track; bind + min, max fills it
  In a free box every child takes x, y, w, h: numbers are design pixels, "40%" a share of the box,
  "content" its own size; "anchor" (top-left top top-right left center right bottom-left bottom
  bottom-right) says what x and y are measured from. A landscape 800x480 glass is 800x480 design pixels.
  ANY node takes "accent": "#RRGGBB": it and what is in it use that accent instead of the page's
  (the document's own "accent" or its palette's). What is written on it is kept readable.
  ANY node may carry "id": it is for tools only (patch_native_scene finds a node by it); the
  renderer never reads a node's id. Only "color" is a colour key ("colour" is ignored), and
  only "font_size" sizes text ("size" is an icon's or a key's).
  Firmware with a renderer up to 6971397 draws the pixel-bold C like an O.
  ANY node takes: font (regular semibold display outfit pixel pixel-bold dot condensed chicago), font_size, letter_space,
  color; and "when": key / "unless": key (+ "is") to be there only while a value is on, or is not.
  "is" may be any JSON value, a string included ("when": "mode", "is": "night"); it must match
  exactly, type and all: "is": "3" does not match the number 3.
  "spin": {"bind": key, "period": ms, "origin": [x, y], "reverse": false} on a line or an arc turns it
  while the value is on (a tape reel is a round box with three lines that spin). Nothing moves on paper.
  "turn" stands a node at an angle instead: {"bind": key, "min": 0, "max": 100, "from": -135, "to": 135}
  (degrees, clockwise, added to how it is drawn) is a dial's needle; "wrap": true a compass. By the
  clock: {"time": "hour" | "minute" | "second"} on a hand drawn pointing at twelve ("sweep": true and
  the second hand glides). A line turns about "origin", an arc about its centre, anything else
  (an icon, a box, a picture) about its middle. An analogue clock is three lines with "turn".
  polygon   points [[x, y], ...] (up to 24), fill, fill_opa, border, border_width, down: {fill},
            action, value, do: a pointer, a tab, a chevron. Filled flat.
  A box also takes "cut": n or [top-left, top-right, bottom-right, bottom-left]: corners cut off
  instead of rounded (filled flat, no shadow, children not clipped to the cut); "grad": "radial"
  with "grad_at": [x%, y%] and "grad_size"; and "glow": colour (+ glow_size, glow_opa) for light around it.
  The whole cards, parts and pictures below can stand inside a box too. An image node or a page
  "background" shows server-rendered artwork (any HTML/CSS/SVG as a dashboard); lay boxes with actions over it.
  GREYSCALE PAPER accepts #RGB, #RRGGBB, @key, @key.field and theme names page, card, card_down,
  text, muted, line, accent, on_accent. Output rounds the composited luma to 2 levels (ink2),
  4 (ink4) or 16 (ink16). The first two keep their default high-contrast themes.
  E1003 (ink16, 4 bits per pixel) honours palette and accent. Solid steps run from #000000 to
  #FFFFFF in increments of #111111. Default "glass": "clean" uses GC16 for full and partial.
  "quick" and "quick-only" request fast grey feedback. "quickest" and "quickest-only" request
  binary A2. Grey changes receive a clean GC16 pass at rest. Prefer clean for accurate tones.
  SIX-COLOUR PAPER (Spectra 6) prints #000000 #FFFFFF #FFFF00 #FF0000 #0000FF #00FF00 solid, and any
  other colour as a fine weave of those (orange is red and yellow). Palette, accent and a node's
  colours hold as on a lit screen; the page is white and text black unless the palette says. Use
  flat areas of colour, keep small text black or white, no gradients, nothing moves, and it takes
  many seconds to print, so design for few changes.

LIVE STACK (tiles that are only there while they matter)
  {"type": "stack", "children": [tile, tile, ...]} takes one place and shows ONE of its children:
  the first whose "while": "<value key>" is on. A child with no "while" is always in the running,
  so put the everyday tile (a clock, the weather) last. Nothing around the stack moves.
    {"type": "stack", "span": [2, 1], "children": [
      {"type": "media", ..., "while": "music_on"},
      {"type": "gauge", "label": "Printing", ..., "while": "printing"},
      {"type": "clock"}]}
  The server says whether something is going on, with a source that answers true or false:
    {"ha": "media_player.x", "on_states": ["playing", "paused"], "linger": 60}
    {"ha": "climate.x", "off_states": ["off"]}        anything but these words
    {"ha": "sensor.battery", "below": 20}            also "above"
  "linger": seconds it stays true after it stops, so a pause does not take the tile away.
  A stack also stands in a free box (give the stack x, y, w, h): each child then fills the whole
  stack, and a child's own x, y, w, h are ignored.
  A sleeping paper screen learns of a change at its next wake, so a stack there can lag by "wake_every".
  "settle": seconds a tile stays once shown (30 on paper, 0 lit), so paper does not print over and over.

REST (a lit screen that dims when nobody is there)
  "rest": {"after": 60, "level": 30, "off_after": 900, "wake": "<value key>",
           "night": {"from": "22:00", "to": "07:00", "level": 5, "awake": 60}}       on the document
  After "after" seconds untouched it goes to "level" percent, after "off_after" dark. At night the
  night's own numbers stand in. A touch wakes it and does nothing else. While the value under "wake"
  is on (a motion or presence sensor) it stays awake. Paper ignores this.

KEYS (what the device's own buttons do; the Sticky and the E1003 have "left", "right", "refresh")
  "keys": {"left": {"page": "home"}, "right": {"action": "<action id>"}, "refresh": false}
  Each is one or more of "page" ("prev", "next", "home", a page id or number), "action" (an id in
  "actions", sent like a button's; "value" is what it sends with it) and "do" (what it changes at
  once, as on a node). false: the button does nothing. A button left out keeps what it always did:
  left the page before, right the next. A long hold of refresh is the device's own (Bluetooth
  setup) and cannot be given away.

HOW THE SCREEN HANGS
  A lit screen can be mounted a quarter turn round or upside down. That is the screen's own
  setting (Screen, How it hangs, in the editor), not the scene's: get_native_scene's glass and
  the preview are already the glass as it hangs, so lay the page out for the size you are given
  and never write "_turn" yourself. Keys beginning with "_" are the server's.

A SENT PICTURE (something sent to the screen from the Send page while it draws a control panel)
  It is shown over the panel on the whole glass; the server adds it to the scene the device is
  handed and takes it out again, so never write it yourself. A panel may say how it leaves:
  "sent": {"for": <seconds, 0 = until it is closed, default 60>, "close": "tap" | "double" | "none"}
  Keys beginning with "_sent" are the server's.

ALERTS (shown over every page while a value is on; they wake a resting screen)
  "alerts": [{"while": "<value key>", "is": <value>?, "kind": "banner" | "page", "icon", "title", "close": "tap" | "double" | "none",
              "text" | "text_bind", "accent": "#RRGGBB", "for": seconds?, "action"?, "opens"?, "node"?}]
  A doorbell, the washing done, a smoke alarm. A tap puts it away (and sends "action", turns to
  "opens"); it returns when the value has been off and is on again. "node" draws it your own way.
  Feed "while" with a source that answers true or false: {"ha": "binary_sensor.doorbell"} or
  {"ha": "sensor.washer", "on_states": ["finished"], "linger": 600}.

DONE ON THE GLASS (no round trip to the house)
  "do" on any node is what a tap changes at once: a source selector, plus and minus, your own tabs.
    {"set": key, "to": value} | {"set": key, "by": 1, "min": 0, "max": 10, "wrap": false}
    {"set": key, "cycle": ["a", "b", "c"]} | {"set": key}            (on to off, off to on)
  One, or a list. On a box or polygon with "action" and no "value", the action is sent WITH the new
  value, so the house hears what the screen already shows. Use it instead of a server
  {"set": ...} action whenever the value only matters to the screen. "do" works inside "hold" too.
  "map" on a node looks what it says up from a value, instead of two nodes with when / unless:
    {"type": "text", "map": {"bind": "door", "text": {"on": "LOCKED", "off": "OPEN"},
                             "color": {"on": "accent", "off": "muted"}}}
  "text" (a text), "icon" (an icon), "color" (text, icon, line, arc), "fill" (a box). A value is
  looked up as written ("playing", "42", "true"), then as "on" / "off", then under "else".

SCROLLING (more than fits)
  "scroll": true on a row, a col, an each, a list, or a box with a "layout": what does not fit is
  reached with a finger. Lit, it follows the finger and runs on; on paper a swipe turns to the next
  windowful and a mark at the edge says how far through. Nothing in it is squeezed: give a child
  "h" in a column and "w" in a row (a card in a row that says neither takes two fifths of the
  window). "snap": "start" | "center" brings a child to rest. A scrolling each or list shows up to
  30 items ("max") and takes the room left where it stands. Use it for a long list, an agenda, a
  strip of tiles; do not use it to hide a page that is simply too full.
    {"type": "each", "bind": "rooms", "scroll": true, "item": {"type": "box", "layout": "row", "h": 44, ...}}
    {"type": "box", "layout": "row", "scroll": true, "snap": "start", "h": 150, "children": [tile, tile, ...]}

TYPING (a field, and keys that come up over the page)
  entry     bind, action, kind ("text" | "number" | "pin"), hint, title, icon, max, size, w
            A tap brings up letters (figures and signs behind "123") or a pad of figures. The tick
            writes what was typed under "bind" and sends "action" with it: a string, or a number
            for "number". A "pin" shows dots, is sent and never kept; with "max" it is sent as its
            last figure goes in. Give the action a "value_key" so the house gets it where it wants it:
              "actions": {"alarm.off": {"ha": "alarm_control_panel.alarm_disarm",
                                        "entity_id": "alarm_control_panel.home", "value_key": "code"}}
              {"type": "entry", "kind": "pin", "max": 4, "title": "Alarm code", "action": "alarm.off"}
            An action of {"set": "<key>"} keeps a typed text or number on the server.

A PAGE THAT FOLLOWS A VALUE, GUARDS, THE LOCK (all on the document unless said)
  "page_bind": "<key>" turns the screen to the page the value names (a page id) when it changes, and
  on start. To map another value to pages:
    "page_bind": {"bind": "sun", "pages": {"below_horizon": "night", "else": "home"}}
    "sources": {"sun": {"ha": "sun.sun"}}
  "guard" ON A NODE that is tapped (toggle, button, key, a box with an action): "confirm" asks
  first; "pin" wants the scene's code. Object form: {"kind": "confirm" | "pin", "title", "text",
  "yes", "no", "code"}. Use confirm for what is annoying to do by accident (a garage door, all
  off) and pin for what children should not do.
    "pin": "2580"                                                    the scene's code
    {"type": "toggle", ..., "guard": {"kind": "pin", "title": "Code for the garage"}}
    {"type": "button", ..., "guard": {"title": "Turn everything off?", "yes": "Turn off"}}
  "lock": {"bind": "<key>", "after": seconds, "pin": "<code>", "title"}: no touch reaches the page
  while the value is on, or after that long untouched (needs a code). With a code a touch brings
  the pad. Feed "bind" from an input_boolean for a cleaning or child lock.
  The code is written in the scene: a fence against a slip or a child, not a safe. An alarm's own
  code goes in an "entry" of kind "pin", which Home Assistant checks.

RESTING, TIMERS, THE ALARM
  "rest" (lit screens) also takes: "page": "<page id>" or "pages": [ids] + "every": seconds, the
  page(s) shown while it rests (a clock, what is playing); "switch": "<key>" (dark while the value
  is off: feed it an input_boolean to turn the screen off from Home Assistant); "now": "<key>"
  (rests at once while on); "shift": true (moves the page a pixel a minute against burn-in).
  "night" takes "page" / "pages" too, and "bind": "<key>" to be the night while a value is on.
  Give the resting page "hidden": true so it has no dot and no swipe lands on it.
  timer    key, label, icon, presets [1, 5, 10], action, action_done: a kitchen timer that counts on
           the screen whatever page is up. Show "<key>.left" anywhere; ring the house with
           "alerts": [{"while": "<key>.done", "title": "The tea is ready"}].
  picker   bind ("07:30"), action, step (5): a time of day set with a key above and below each figure.
           Give the action {"ha": "input_datetime.set_datetime", "entity_id": ..., "value_key": "time"}.
  "alarm": {"at": "<key holding 07:30>", "on": "<key>", "title", "action", "snooze": 9} on the
  document rings over every page with Snooze and Stop, and sends the action "ringing" / "snoozed"
  / "stopped" so an automation can sound it.
  text     "roll": true keeps a long line to one line that rolls round on a lit screen (on paper
           it ends in dots). The line stands at the TOP of the text's height, not in its middle.
           Always give it "h" of at least one line: about 1.2 x font_size (the dot face 1.43 x,
           chicago 1 x; regular 20 needs h 24). Shorter, a long line has its foot cut off and a
           line that fits across goes BLANK (it scrolls upward instead). With no "h" it takes
           the body height (about 23) whatever its face.
  ICONS    any Phosphor icon name works (phosphoricons.com), not only the common ones.

MOVING ICONS (lit screens; paper stands still)
  "motion" on any node, an icon most of all: "spin" (a fan, a wait), "pulse", "beat" (a heart),
  "swing", "shake" (a bell), "bounce", "float". As a word it runs always; to run only while
  something is on: {"kind": "spin", "bind": "<value key>", "is": <value>?, "period": ms?, "delay": ms?}.
    {"type": "icon", "icon": "fan", "size": 48, "motion": {"kind": "spin", "bind": "fan_on"}}
  How far each goes, about the node's middle (default period in ms):
    spin    a whole turn (1600)           pulse   swells to 14% larger and back (1800)
    beat    two swells, 19% then 11% (1200)   swing   14 degrees each way (2400)
    shake   20 degrees each way, dying away in the first half, then still (2200)
    bounce  10 design px up and down in the first 3/5, then still (1500)
    float   4 design px up and down (3200)
  These are small: a pulse on a small icon is easy to miss. Check them with
  render_native_preview(frames=...), which outlines what moved.
  The period is at least 100 ms.
  A spin can turn faster as a level rises (renderer newer than dec5edd): "speed_key" names a
  percentage (0 to 100) and "period_at_100" the period at 100; the period runs evenly from
  "period" at 0 to "period_at_100" at 100. "bind" still starts and stops it.
    {"type": "icon", "icon": "fan", "motion": {"kind": "spin", "bind": "fan",
     "speed_key": "speed", "period": 3000, "period_at_100": 600}}
  "blink" on any node flashes it: {"period": 1000, "on": period/2, "delay": 0, "low": 0,
  "smooth": false, "bind": key?}: shown for "on" ms of every "period" (at least 40), at "low"
  percent opacity the rest; "smooth": true breathes down and up instead; "delay" (first start
  only) sets one behind another, so a row chases.
  "drift" on any node moves it to and fro: {"x": 0, "y": 0, "period": 1000, "delay": 0,
  "back": true, "bind": key?} (x, y in design px), eased; "back": false starts again from
  where it began. Without "bind" either always runs; with one, only while the value is on
  (true, a non-zero number, "on", "true"; not "playing", and no "is"). Never on paper.
  "spin" on a line or an arc needs a "bind": it turns only while that value is on. Without
  one an arc stands still and a LINE IS NOT DRAWN AT ALL. For something that always turns,
  use "motion": "spin" instead.
  More icons: backspace arrow-fat-up keyboard magnifying-glass spinner circle-notch
  arrows-clockwise video-camera ("circle-notch" with "spin" is a wait).

MORE PARTS
  dial      bind, action, min, max, step, start (135), end (45), width, color, track, knob:
            a ring with a knob to take round; sends the number where the finger lifts
  graph     history (a key holding a list of numbers), history2 (a second series behind it),
            kind ("line" | "bars"), range (true: its highest and lowest written beside it), unit, base
            Several series, each its own (at most 6): "series": [{"history": key, "label",
            "color": "#RRGGBB", "kind": "line" | "area" | "step" | "bars", "axis": "left" | "right",
            "unit", "precision", "band": true (the lowest and highest of each stretch, shaded; the line
            is drawn over it with no area fill), "average": true (a dashed line at the series' mean)}].
            On the graph: "stacked": true (bars one on another, for 2+ bar series), "axes", "grid",
            "legend", "scrub" (a finger along it reads each point: on by itself when "series" is
            given; a graph of only history / history2 scrubs only with "scrub": true).
            A word unit ("W", "kWh") is written on the top scale label only, a sign ("°", "%") on
            every label. A series of only 0 and 1 gets an off / on scale. The mean is shown in the
            legend, or with no legend as a pill at the end of its line. Over 720 points a series is
            averaged down. A null is a gap in the line; the old history / history2 graph holds the
            last value over it instead. Feed each series from a history source with "detail": true.
            "step" suits on and off (a heater):
              "sources": {"temp_h": {"history": "sensor.lounge_temp", "hours": 24, "points": 96, "detail": true},
                          "heat_h": {"history": "switch.heater", "hours": 24, "points": 96, "detail": true}}
              {"type": "graph", "w": 360, "h": 160, "axes": true, "legend": true, "series": [
                {"history": "temp_h", "label": "Lounge", "kind": "area", "unit": "°", "band": true},
                {"history": "heat_h", "label": "Heater", "kind": "step", "axis": "right", "color": "#12A594"}]}
  heatmap   bind (a list of numbers, or of lists: weeks of days), rows (7), gap, radius, color, empty:
            a year of days as squares, each as dark as it was busy
  stepper   bind, action, min, max, step, unit, size: a number with a large key either side
  segments  bind, action, size, options: ["A", "B"] or [{"label", "value", "icon"}]: one in force
  text      a bound number takes "precision", "prefix" and "unit"
  each      bind (a list), item (a node), max (6), layout ("col" | "row"), gap, empty (a node), scroll:
            the item node drawn once for every item of the list. Inside it "$" is the item:
            "bind": "$.title", "fill": "@$.color", or "bind": "$" for a list of plain strings.
            An item in a column needs "h", in a row "w".
            "place" on each stands the items freely by their middles. Give them w and h.
            {"x": "$.x", "y": "$.y"} in design pixels from top left, or add "percent": true for 0..100.
            {"bearing": "$.angle", "distance": "$.km", "range": 50} clockwise from north, from the
            centre to half the shorter side. Numbers may be constants or item paths. Missing or
            out of bounds: no mark. Add "ease": 400 in place to move by list index on lit glass
            over 400 ms (max 5000). Paper sets it at once. Older firmware stacks the marks.
            Add "by": "$.flight" to place for stable unique string or number identities across
            reorders and count changes. Add "fade": 800 there to fade arrivals and departures for
            800 ms (up to 5000). New items rise 12 pixels with ease. Paper and first draw are still.
            With "fade_out_first": true inside place, new entries wait for departing entries
            to finish fading. Each phase takes fade ms. Retained entries move immediately.
            Coordinates can also be arrays by slot, e.g. "x": [60,180], "y": 80. On each,
            "following": [node, ...] gives the second and later places their own designs, each
            with its own $ paths. Missing slots use item. Bind one picture key per place.
            On each, "layouts": [{"max": 1, "x": [380], "y": [220]}] changes the positions
            for a short list. First max covering the count shown wins. Its optional "items"
            array replaces designs from the first place. Missing slots keep item or following.
            Give the usual arrangement too for longer lists and older screens.
            With by and ease, proportional size changes ease about the retained item's centre
            on lit glass. Separate placed lists let a picture move while its old label fades.
            On the item: "turn": {"bind": "$.heading", "max": 360, "wrap": true} for its heading.
  A key may be a path into a value anywhere a key is taken: "picked.title", "events.2.text".
  key       "label" puts a word under the icon; "hold": true needs a long press (a garage door)
  The chart card takes kind, history2 and range too.

WHOLE CARDS (fixed layout, each takes label and icon)
  value    bind, unit, precision, caption | caption_bind, history
  gauge    bind, unit, min, max, precision
  state    bind, caption_bind                      a word: "not_home" reads "Not home"
  toggle   bind, action, on, off
  light    bind, action, level, action_level, min, max, step
  slider   bind, unit, min, max, step, action
  climate  bind, target, unit, step, min, max, action
  media    bind, title, artist, art, action, action_next, action_previous
  weather  bind, unit, condition, forecast, sky   ("sky": true draws the weather across the whole card, moving on a lit screen)
  actions  bind, caption_bind, keys: [{icon, action}]   up to five keys
  chips    bind, options | options_bind, action
  list     bind, max, action, scroll               with action, rows can be ticked; "scroll": true for a long one
  chart    bind, unit, history
  clock    hours ("24" | "12"), date, caption_bind   the time fits the card's WIDTH only (112 down to
           44 design px), never its height: a card 380 wide loses its date under about 150 high
           and the foot of the time under about 120 (a narrower card has a smaller time). It
           keeps its own face: font, font_size, letter_space and align do not reach it ("color"
           tints it). For a small or styled clock use a text with "time", or (renderer newer than
           6971397) "style": "text", a plain time label that takes align, muted, hours, flip,
           flip_start, font, font_size and color.
  image    bind, frame, every, live                bind names a picture key; "every": seconds asks again (a camera's still);
           "live": true (or frames a second, 5 by default, 30 at most) is a camera as it is on a lit
           screen: the next picture is asked for as soon as the last has come. Paper takes one a minute.
           "quality": "medium" | "low" on a live one sends a smaller, lighter picture: more pictures a
           second, each a little softer (a screen that can scale brings it back up to size).
           "open": true: a tap opens the picture to the whole screen (a camera goes on playing there);
           a tap anywhere, or a turn of the page, puts it away. Good on a camera in a tile.
  print    bind (0..100), state, remaining (+ remaining_in: min|h|s), layer, layers, nozzle, bed, title, art
           a print job on one card; leave out what the printer does not say
  button   action | page
  Any node may carry "opens": "<id of a page with detail: true>".
  To open what was tapped: "put": "picked", "from": "$", "opens": "event" on the item of an
  each copies the tapped item under "picked" and shows the page, which binds "picked.title" and
  the rest; the page may carry "title_bind": "picked.title" and a "pad" of its own. A list card
  takes "put" and "opens" too, for its rows. One detail page then serves every item.
  Icons are Phosphor names from the device's set, e.g. house lightbulb thermometer drop fan lock
  music-notes play pause skip-back skip-forward power sun moon cloud-sun calendar list-checks
  camera garage robot shield-check timer user arrow-up arrow-down plus minus check x.

NATIVE WIDGETS
  native_scene_guide also returns "native", the installed faces. get_widget_options(key) returns
  each face's "root" and "sources". Pick a matching glass (lcd, ink2, ink4, ink6, ink16) and minimum
  [width, height] in design pixels. Unless a look is requested, use the first compatible
  variant in manifest order (Cream for Backyard Birds), then the largest size that fits.
  Give root.id a fresh name and replace the face_nw_ prefix
  with that name plus _nw_ on all its bindings and source keys. Add the sources unchanged.
  Put a card root into a grid with at and span, or a page root on a new page with pad: 0.
  An ink16 screen also accepts ink4 faces.
  "settings" lists the public cell options, their types, choices and required flags.
  "ask" names optional text options on older faces. Save native_face (the face file) on
  each source and put the same chosen values under options on every widget source
  (inside picture on a picture source). Never put a password or token in a scene.
  Keep native_bytes and rows: they limit what the widget sends. A picture field sends a short
  word and the picture is fetched separately. A card and a page each need their own prefix.

VALUES
  bind and the other *_bind / title / artist / target / level / history keys name VALUE KEYS.
  "data" holds what each key shows until something sets it. "sources" says where a key's value
  comes from; a key with no source is held by the server and set by a {"set": key} action.
    {"ha": "sensor.x"}                          the entity's state (numbers as numbers)
    {"ha": "light.x", "attribute": "brightness", "percent_of": 255}
    {"ha": "lock.x", "on_state": "locked"}      true while the state is that word
    {"todo": "todo.x"}  {"calendar": "calendar.x", "days": 2}  {"forecast": "weather.x"}
    A calendar's items are {text, detail, icon, title, start, end, day, where, notes, all_day}.
    {"history": "sensor.x", "hours": 24, "points": 48}   a list of numbers, oldest first, for a graph
    {"history": "sensor.x", "hours": 168, "points": 168, "detail": true}   the same as an object:
        {"points": [n | null, ...], "from": <epoch s>, "to": <epoch s>, "tz": <s east of UTC>?,
         "min": [...], "max": [...]}, evenly spaced from "from" to "to" (epoch seconds or ISO 8601
        text, if you write one yourself); "tz" for the time labels (the server gives it when a zone
        is set under Settings; without it the screen works the zone out from its clock, else UTC);
        null while the entity was unavailable; min and max per point for a series' "band"; on/off,
        open/closed, home/not_home, detected/clear and locked/unlocked as 1 and 0. "hours" 1 to 2160 (90 days), "points" 2 to 400. Past 48 hours
        it is read from Home Assistant's hourly statistics where the entity has them. A firmware
        older than "series" draws only a plain list: give it "history" from a source without detail.
    {"widget": "<widget key>", "options": {...}, "field": "current.temp", "every": 300}
        ANY Tesserae widget's own data, as a value: the same data a dashboard's data element binds.
        Find the key with list_widgets, its options with get_widget_options, and the paths with
        probe_widget_data(key, options) (it also says live | sample | error: never ship a sample).
        "field" takes "a.b", "days[0].high", and a pluck "hourly[].temp" (a list of numbers, for a
        graph). For a list component give the list's path and "rows": {"text": "title",
        "detail": "time", "icon": ""} naming which field of each item is which.
    {"json": "https://api.example.org/thing", "field": "a.b", "every": 600}
        a public web API that answers JSON and needs no key, read by the same paths ("count": true
        gives how many items a list has; "rows" as above). One fetch feeds every key on that address.
        Mind the API's rate limit when choosing "every" (seconds, 60 at the least).
    {"picture": {"ha": "media_player.x" | "camera.x"}, "every": 30}
    {"picture": {"page": "<dashboard id>"}, "every": 300}     a Tesserae dashboard as a picture
    {"picture": {"widget": "<widget id>", "options": {...}}}  one Tesserae widget as a picture
    {"picture": {"widget": "<key>", "options": {...}, "field": "items[0].thumb"}}
        a picture whose web address is IN a widget's data (a story's thumbnail, the day's photograph)
    {"picture": {"url": "https://..."}}                        a picture on the public web
    {"picture": {"file": "<name>", "over": "#RRGGBB", "tint": "#RRGGBB"}}
        a picture or logo uploaded in the editor: shown whole on "over" (the colour it stands on),
        and with "tint" only its shape is kept, in that colour
    {"ha": "light.x", "attribute": "rgb_color", "as": "color"}   the lamp's colour as "#RRGGBB":
        give a tile "accent": "@<that key>" and it takes the colour of its light

CONVERTING A SOURCE'S VALUE
  Any source (ha, widget, json, history, calendar, todo, forecast) takes "convert": one step or a
  list of steps, done in order after its "field" and its own changes (percent_of, on_state ...)
  and before "count" and "rows". A plain string is a time pattern: "H:mm" is {"time": "H:mm"}.
  Null in is null out, and a step that cannot do what it says to a value (a time that is not one,
  a word to scale) gives null, so the glass shows the key's "data" default. Steps:
    TIME (from ISO 8601 text, or epoch seconds or milliseconds)
    {"time": "ddd H:mm", "tz": "Europe/Paris"?}   the time as text, in the zone set under Settings
        (or "tz"). Tokens: YYYY YY M MM MMM MMMM D DD ddd dddd H HH h hh m mm s ss a A; [text] as is
    {"minutes_until": true}  {"minutes_since": true}   whole minutes, rounded down
    {"relative": true}       "in 5 min", "3 h ago", "in 2 d", "now" (within a minute)
    DURATION (from seconds)
    {"duration": "m:ss" | "h:mm:ss" | "h:mm" | "words"}   "words" is "1 h 20 min", "45 s"
    NUMBERS (on a list of numbers each one; on a history with "detail" its points, min and max)
    {"scale": 0.5}  {"offset": -2}  {"round": 1}  {"clamp": [0, null]}  {"minutes": true} (seconds
        to whole minutes, toward nought)
    {"unit": "lb>kg"}   also kg>lb oz>g g>oz F>C C>F K>C C>K W>kW kW>W Wh>kWh kWh>Wh mi>km km>mi
        m>ft ft>m cm>in in>cm mm>in in>mm km/h>mph mph>km/h m/s>km/h km/h>m/s hPa>inHg inHg>hPa
        l>gal gal>l s>min min>s s>h h>s ms>s s>ms; B>KB B>MB B>GB KB>MB MB>GB (1000s), B>KiB B>MiB B>GiB (1024s)
    TEXT
    {"case": "upper" | "lower" | "title"}  {"truncate": 12} (at most 12 characters, the last an ...)
    {"replace": ["from", "to"]}  {"regex": ["pattern", "replacement"]} ("\\\\1" in JSON for the first group)
    {"map": {"on": "Open", "off": "Shut"}, "else": "{} ?"}   looked up as text; "else" ({} is the
        value) for the rest; with no "else" the rest is left as it is
    LISTS (of objects; a path as in "field", "" or "$" for the item itself)
    {"filter": {"field": "kind", "equals": v | "not": v | "matches": "regex"}}   keeps the items that
        pass ("equals" compares as text when the types differ: 2 matches "2")
    {"sort": "start", "desc": false}   nulls last; ISO times sort as times
    {"limit": 5}
    {"fields": {"name": spec, ...}}   adds or replaces a field on each item (or on one object). spec:
        "path", or {"field": "path" | ["path", "else this path"], "convert": steps}, or
        {"minus": ["a", "b"], "convert": steps}: a less b, in seconds for two times
  In "rows" an entry may be {"field": "path", "convert": steps}: that one keeps its type (a number
  stays a number). A plain path is a line of text, as ever.
  Warnings name a step that is not one, a bad pattern, zone or unit, a filter with no test.
  WORKED EXAMPLE: the next trains. Each row gives the time it is due by the server's clock and
  counts down on the glass from the raw time; above them the next train to the City, with how late it runs.
  A time text in a row ignores "w": in an each's item lay them out in a free box by x and w.
{
  "sources": {
    "trains": {"widget": "public_transport_times", "options": {"stop_id": 1226, "route_type": 0},
      "field": "departures", "every": 60,
      "convert": [{"sort": "scheduled"}, {"limit": 5},
        {"fields": {"due": {"field": "scheduled", "convert": "H:mm"},
                    "leaves": {"field": ["estimated", "scheduled"]}}}]},
    "city": {"widget": "public_transport_times", "options": {"stop_id": 1226, "route_type": 0},
      "field": "departures", "every": 60,
      "convert": [{"filter": {"field": "direction_name", "equals": "City"}},
        {"sort": "scheduled"}, {"limit": 1},
        {"fields": {"leaves": {"field": ["estimated", "scheduled"]},
                    "late": {"minus": ["estimated", "scheduled"],
                             "convert": [{"minutes": true}, {"clamp": [0, null]}]}}}]}
  },
  "data": {"trains": [], "city": []},
  "pages": [{"id": "trains", "title": "Trains", "root": {"type": "box", "children": [
    {"type": "text", "clock_of": "city.0.leaves", "format": "H:mm", "text": "--:--",
     "font": "display", "font_size": 64, "x": 16, "y": 12, "w": 200, "h": 80},
    {"type": "text", "text": "To the City", "muted": true, "x": 232, "y": 16, "w": 200, "h": 20},
    {"type": "text", "until": "city.0.leaves", "text": "", "font_size": 28, "x": 232, "y": 38, "w": 200, "h": 34},
    {"type": "text", "bind": "city.0.late", "suffix": " min late", "when": "city.0.late",
     "x": 232, "y": 74, "w": 200, "h": 20},
    {"type": "each", "bind": "trains", "x": 16, "y": 110, "w": 400, "h": 220, "item": {"type": "box", "h": 40, "children": [
      {"type": "text", "bind": "$.due", "x": 0, "y": 8, "w": 64, "h": 24},
      {"type": "text", "bind": "$.direction_name", "x": 76, "y": 8, "w": 200, "h": 24},
      {"type": "text", "until": "$.leaves", "align": "right", "x": 288, "y": 8, "w": 96, "h": 24}]}}]}}]
}
  "leaves" is the raw time (UTC, with its "Z"), so the glass counts it down; "due" is text for
  reading only. "late" is null when the stop has no live time, and the "when" then hides the tag.

ACTIONS
  A node's action is an id in "actions":
    {"ha": "light.toggle", "on": "light.turn_on", "off": "light.turn_off", "entity_id": "light.x"}
    {"ha": "light.turn_on", "entity_id": "light.x", "value_key": "brightness_pct"}   the value sent goes in the call
    {"ha": "scene.turn_on", "entity_id": "scene.x", "data": {...}}
    {"ha": "media_player.volume_set", "entity_id": "media_player.x", "value_key": "volume_level", "scale": 0.01}
        "scale" multiplies a number before it is sent: a 0 to 100 slider for a call that wants 0 to 1
    {"todo": "todo.x"}                          ticks the item a list row names
    {"set": "<value key>", "to": <value>?}      sets a value the server holds

EXAMPLE: a music card with centred controls and a progress bar, from parts
  {"type": "card", "label": "Kitchen", "icon": "music-notes", "cross": "center", "gap": 8, "children": [
    {"type": "space"},
    {"type": "text", "bind": "track", "style": "title", "align": "center"},
    {"type": "text", "bind": "artist", "muted": true, "align": "center"},
    {"type": "space"},
    {"type": "bar", "bind": "progress"},
    {"type": "row", "align": "center", "cross": "center", "gap": 16, "children": [
      {"type": "key", "icon": "skip-back", "action": "m.prev"},
      {"type": "key", "icon": "play", "icon_on": "pause", "bind": "playing", "size": 60, "action": "m.toggle"},
      {"type": "key", "icon": "skip-forward", "action": "m.next"}]}]}

A HOLD
  A tap is each component's own. ANY node may also carry "hold": {...}: what a finger that stays
  on it does. It takes "action" (+ "value"), "put" + "from", "opens", done in that order, and the
  tap that would follow is not sent: "hold": {"opens": "lamp"}. Add "mark": true for a small grip
  at the node's foot, so it can be seen that there is more under it.
  hue    bind, action, size, saturation: a strip of every hue with a knob. Bound to [hue, saturation]
         (a light's hs_color attribute) it sends [hue, saturation]:
           sources {"ha": "light.x", "attribute": "hs_color"}
           actions {"ha": "light.turn_on", "entity_id": "light.x", "value_key": "hs_color"}
         "kind": "warmth" + min, max (kelvin) runs warm to cool and sends a number, for
         value_key "color_temp_kelvin".
         "kind": "wheel" (renderer newer than dec5edd) is a round colour wheel in a w x h box:
         hue around it, saturation from the white middle (0) to the rim (100); it reads and sends
         [hue, saturation] like the strip. Leave room around it for the knob (size + 12 px). It
         keeps up to 144 KiB while its page is built: use the strip on a board short of memory.
           {"type": "hue", "kind": "wheel", "w": 220, "h": 220, "size": 14, "bind": "colour", "action": "colour.set"}
         On PAPER the hues are greys: use segments with named options instead:
           {"type": "segments", "action": "...", "options": [{"label": "Red", "value": [0, 100]}, ...]}
  HOLD PAGES, WORKED OUT FOR YOU: put "touches": "auto" on the document, and give a tile "id"
  and "entity": "<entity_id>". On save the server gives each such tile "hold": {"opens": "<id>_more"}
  and builds that detail page from what the entity can do: a lamp's brightness, colour and warmth
  (named colours on paper), a blind's position, a thermostat's modes, a player's volume and source,
  a sensor's day and week of history. It never replaces a hold you wrote, and "hold": false opts a
  tile out. Keys and pages named "<id>_more..." are the server's: leave them be. The result of
  set_native_scene names the tiles that were given a page ("hold_pages_made_for").

COLOURS THAT ARE VALUES
  Any colour may be "@key" or "@key.field": the colour held under that value key, followed as it
  changes with a short fade on a lit screen. A bar takes "color" and "track" for this.
    sources: {"cover": {"palette": {"ha": "media_player.x"}}}
  gives a readable dark theme sampled from the entity's picture (an album's cover), as an object:
  page, card, card_down, accent, accent2, on_accent, text, muted, line, glow. Use them as
  "fill": "@cover.page", "color": "@cover.text", "fill": "@cover.accent" and so on, and the page
  takes the colours of each record as it starts. "palette_bind": "cover" on the document also puts
  that palette under the built-in cards. Give "data" a first palette so the page has colours
  before the first one arrives. Paper ignores all of this.

WORKFLOW
  list_devices -> get_native_scene(device_id) -> edit -> render_native_preview(device_id, scene)
  -> LOOK and fix -> set_native_scene(device_id, scene). Always look before you save.
  Both answer with WARNINGS: an unknown icon, type or key, a bind or action that names nothing,
  an "opens" that names no page, each with its page and node path. The scene still saves and
  draws; a warning is a part that will be blank or dead. Fix them.
  A page that moves: render_native_preview(..., frames=4, span_ms=2000, glass="lcd") gives the
  page at four moments with what moved outlined. Look at it for every blink, drift, motion,
  spin and roll: one still picture cannot show them.
  A LARGE SCENE: get_native_scene(save_path=...) writes it to a file, set_native_scene and
  render_native_preview take scene_path=... in place of scene, and patch_native_scene changes
  one page (by index, id or title) or one node (by its "id") without sending the rest.
  Give the nodes you will come back to an "id".
  set_native_scene(device_id, scene, enabled=True) also sets the device to draw it: without that it
  keeps showing its dashboards (the result's "enabled" says how it stands). It changes over at its
  next check-in. Saving sends the scene to a connected screen at once. A type the device's firmware does not
  know is left out, so the rest still draws. Keep get_native_scene's keys you did not mean to change.
  A screen can have several control panels, each a scene with a name; one of them is the one it
  draws. get_native_scene lists them ("panels", "shown"). Asked for a new panel, save it with
  set_native_scene(device_id, scene, new_panel="Its name") so the ones already there are kept.
"""
