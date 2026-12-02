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
   "orientation": "portrait"?, "look": "soft"|"os7", "theme": "dark"|"light", "palette": {...}?,
   "scale": 1, "pad": 16}
  A page: {"id", "title"?, "root": node, "detail": true?, "background": "<picture key>"?}
  Sizes are design pixels: one is a glass pixel on a glass 480 on its short side.
  A paper glass draws in four greys or black and white and ignores theme and palette.

LAYOUT NODES
  grid   cols, rows, gap, children. A child carries "at": [col, row] and "span": [cols, rows].
  row / col   gap, align, cross, children. A child may carry "grow".
  card   label, icon, gap, align, cross, children. A plain card around other nodes.
  align (along the flow): start center end between around evenly. cross: start center end.

PARTS (lay these out yourself inside a card, a row or a col: any layout is a scene change)
  text   text | bind, style (caption label body strong title number hero), muted, align (left center right)
  icon   icon, size, muted
  key    icon, size, action; with bind + icon_on it shows icon_on while the value is on or "playing"
  bar    bind, min, max, size; with action (+ step) it can be dragged and sends the number
  space  takes the room that is left

WHOLE CARDS (fixed layout, each takes label and icon)
  value    bind, unit, precision, caption | caption_bind, history
  gauge    bind, unit, min, max, precision
  state    bind, caption_bind                      a word: "not_home" reads "Not home"
  toggle   bind, action, on, off
  light    bind, action, level, action_level, min, max, step
  slider   bind, unit, min, max, step, action
  climate  bind, target, unit, step, min, max, action
  media    bind, title, artist, art, action, action_next, action_previous
  weather  bind, unit, condition, forecast
  actions  bind, caption_bind, keys: [{icon, action}]   up to five keys
  chips    bind, options | options_bind, action
  list     bind, max, action                       with action, rows can be ticked
  chart    bind, unit, history
  clock    hours ("24" | "12"), date, caption_bind
  image    bind, frame                             bind names a picture key
  button   action | page
  Any node may carry "opens": "<id of a page with detail: true>".
  Icons are Phosphor names from the device's set, e.g. house lightbulb thermometer drop fan lock
  music-notes play pause skip-back skip-forward power sun moon cloud-sun calendar list-checks
  camera garage robot shield-check timer user arrow-up arrow-down plus minus check x.

VALUES
  bind and the other *_bind / title / artist / target / level / history keys name VALUE KEYS.
  "data" holds what each key shows until something sets it. "sources" says where a key's value
  comes from; a key with no source is held by the server and set by a {"set": key} action.
    {"ha": "sensor.x"}                          the entity's state (numbers as numbers)
    {"ha": "light.x", "attribute": "brightness", "percent_of": 255}
    {"ha": "lock.x", "on_state": "locked"}      true while the state is that word
    {"todo": "todo.x"}  {"calendar": "calendar.x", "days": 2}  {"forecast": "weather.x"}
    {"picture": {"ha": "media_player.x" | "camera.x"}, "every": 30}
    {"picture": {"page": "<dashboard id>"}, "every": 300}     a Tesserae dashboard as a picture
    {"picture": {"widget": "<widget id>", "options": {...}}}  one Tesserae widget as a picture

ACTIONS
  A node's action is an id in "actions":
    {"ha": "light.toggle", "on": "light.turn_on", "off": "light.turn_off", "entity_id": "light.x"}
    {"ha": "light.turn_on", "entity_id": "light.x", "value_key": "brightness_pct"}   the value sent goes in the call
    {"ha": "scene.turn_on", "entity_id": "scene.x", "data": {...}}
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

WORKFLOW
  list_devices -> get_native_scene(device_id) -> edit -> set_native_scene(device_id, scene).
  Saving sends the scene to a connected screen at once. A type the device's firmware does not
  know is left out, so the rest still draws. Keep get_native_scene's keys you did not mean to change.
"""
