"""What's new: a short, pictured list shown once after an update.

The changelog is complete and long. This is the other thing: a handful of
entries per release, each with a picture, a sentence or two and where to find
it, raised as a dialog the first time the admin is opened on a new version.

How it decides what to show:

* ``settings.app.whats_new_seen`` is the version whose entries the operator
  has already been shown. An entry is pending while it is newer than that and
  no newer than the running version.
* An install that has never recorded one is either new or older than this
  feature. A new install records the running version when the setup wizard is
  first opened, so it is shown nothing; an older one is shown the newest
  release's entries, once.
* ``settings.app.whats_new_off`` turns the dialog off. Closing it records the
  running version either way, so turning it back on later does not replay
  what was missed.

Adding to it: one :class:`Entry` in :data:`ENTRIES` under the release it
ships in, and its picture under ``static/whats-new/``. Pictures are drawings
(SVG), not screenshots, so they do not go stale with every restyle. Keep a
release to five or six entries; the rest belongs in ``CHANGELOG.md``.

mypy --strict applies to this module, see pyproject.toml.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from flask import Blueprint, Flask, current_app, flash, redirect, request, url_for
from werkzeug.wrappers import Response

from app.redirects import local_return_path
from app.semver import is_strictly_newer, parse_version
from app.state.settings_store import SettingsStore

bp = Blueprint("whats_new", __name__, url_prefix="/whats-new")

SEEN_KEY = "whats_new_seen"
OFF_KEY = "whats_new_off"
SURVEY_VERSION = "0.583.0"

# ``?whats-new=1`` on any admin page raises the newest release's entries
# again, whatever has been seen. Settings, System links to it.
FORCE_ARG = "whats-new"

# Whether the dialog is raised unasked. The test suite turns this off
# (tests/conftest.py): its apps are set up as finished installs with no
# version recorded, exactly the case that is shown the dialog, and a dialog
# over the page would get between every browser test and what it clicks.
AUTOSHOW = True


@dataclass(frozen=True)
class Entry:
    """One thing worth a look.

    ``image`` is a file under ``static/whats-new/`` and ``alt`` says what it
    shows. ``where`` is the path a person follows to find the thing.
    ``endpoint`` (with ``link``, its label) makes a button that goes there.
    """

    version: str
    key: str
    tag: str
    title: str
    body: str
    where: str
    image: str
    alt: str
    endpoint: str = ""
    link: str = ""


# Newest release first; within a release, in the order they are shown.
ENTRIES: tuple[Entry, ...] = (
    Entry(
        version="0.586.0",
        key="native-face",
        tag="Control panels",
        title="Add a widget's native face to a control panel",
        body=(
            "A widget can now ship a face that the screen draws itself. "
            "Overhead and Backyard Birds are the first: update them in Widgets, "
            "then add a card or a page to a panel. "
            "The screen needs firmware 1.78.0 or later."
        ),
        where="Control panels → open a panel → Add → Native widgets",
        image="native-face.svg",
        alt="A screen showing three aircraft drawn by the Overhead widget's native face.",
    ),
    Entry(
        version="0.586.0",
        key="native-badge",
        tag="Widgets",
        title="Find widgets with a native face",
        body=(
            "Browse marks widgets that ship a native face and can show only those. "
            "A widget's details list the faces, the displays they suit and its looks."
        ),
        where="Widgets → Browse catalog → Native face",
        image="native-badge.svg",
        alt="A widget card in Browse with a Native face badge.",
        endpoint="marketplace.browse",
        link="Open Browse",
    ),
    Entry(
        version="0.584.0",
        key="tess-local",
        tag="Tess",
        title="Connect Tess to a local model",
        body=(
            "Chat and draft dashboards with a model running on your own computer. "
            "Connect Ollama, LM Studio, llama.cpp or a compatible server, "
            "choose a model and select Test chat."
        ),
        where="Tess settings → Chat provider → Local model",
        image="tess-local.svg",
        alt="Tess connected to a local model server with Ollama selected.",
        endpoint="agent_page.index",
        link="Open Tess",
    ),
    Entry(
        version="0.584.0",
        key="solid-inks",
        tag="Displays",
        title="Check each ink on your display",
        body=(
            "Palette swatches and solid fills now skip tone adjustments and dithering. "
            "Each bar shows a single ink. Use the grayscale ramp or a photo to see "
            "how your calibration settings affect an image."
        ),
        where="Displays → Calibrate → Colour test patterns",
        image="solid-inks.svg",
        alt="Six solid bars of black, white, yellow, red, blue and green on an e-paper display.",
    ),
    Entry(
        version="0.583.0",
        key="new-year",
        tag="Happy New Year!",
        title="A massive thank you",
        body=(
            "Whether you’ve put Tesserae on your kitchen wall, shared a dashboard, "
            "reported a bug or helped someone get their first display working, thank you. "
            "Seeing what you build is my favourite part of working on Tesserae. "
            "Happy New Year to you and yours!"
        ),
        where="— Kayden",
        image="new-year.svg",
        alt="Happy New Year! Fireworks light up the city and the water below.",
    ),
    Entry(
        version="0.583.0",
        key="tess-canvas",
        tag="Dashboards",
        title="Design a dashboard with Tess",
        body=(
            "Describe the display you want or start with an illustrated example. "
            "Open a copy in Canvas to move the elements and change the sample data. "
            "You can explore the designs without an API key."
        ),
        where="Tess → Explore e-ink designs → Open a copy in Canvas",
        image="agent.svg",
        alt="A request for a kitchen dashboard beside an example with weather and an agenda.",
        endpoint="agent_page.index",
        link="Open Tess",
    ),
    Entry(
        version="0.582.0",
        key="widget-copy",
        tag="Dashboards",
        title="Copy a widget into an empty cell",
        body=(
            "Choose a widget you’ve already set up. The copy fits the new cell. "
            "Change its settings or point it at a different room without affecting the original."
        ),
        where="Dashboard editor → Empty cell → Copy from this dashboard",
        image="widget-copy.svg",
        alt="A temperature widget copied from a wide dashboard cell into a smaller one.",
        endpoint="pages.library",
        link="Open Dashboards",
    ),
    Entry(
        version="0.582.0",
        key="lineup-choice",
        tag="Lineups",
        title="Choose which lineup takes a turn",
        body=(
            "Give overlapping lineups different priorities. The higher number wins when "
            "both sends are due together. In Home Assistant, use Lineup override to pick "
            "one lineup for a display until you switch back to automatic."
        ),
        where="Lineups → Priority, or Home Assistant → Your display → Lineup override",
        image="lineup-choice.svg",
        alt="Two lineups are due at 8 am. The commute lineup wins with priority 5 over priority 1.",
        endpoint="decks.index",
        link="Open Lineups",
    ),
    Entry(
        version="0.582.0",
        key="gtfs-saved",
        tag="Transit",
        title="Save a stop once and reuse it",
        body=(
            "Give each stop a nickname, choose a direction and add your walking time. "
            "Pick the stops you need on each dashboard or use every saved stop on that feed."
        ),
        where="Widgets → GTFS / GTFS-RT → GTFS Stop Finder",
        image="gtfs-saved.svg",
        alt="Saved transit stops called Home and Office along the same route.",
    ),
    Entry(
        version="0.582.0",
        key="gallery-pair",
        tag="Photos",
        title="Show two portraits side by side",
        body=(
            "Split view pairs portraits in a wide cell or stacks two landscapes in a tall one. "
            "A photo that already fits the cell stays on its own."
        ),
        where="Picture, Gallery → Orientation → Split view",
        image="gallery-pair.svg",
        alt="Two portrait photos of mountains and a sunny beach sharing one wide display.",
    ),
    Entry(
        version="0.581.0",
        key="studio-room",
        tag="Home Assistant",
        title="Drag a whole room onto your panel",
        body=(
            "Choose a Home Assistant area and drag Create page onto the screen. "
            "You’ll see the layout before you drop it. To make pages for all your "
            "areas at once, clear the search, select All entities and choose Build home."
        ),
        where="Dashboards → New dashboard → Control panel. Enable Native screens in Settings → System → Features first.",
        image="studio-room.svg",
        alt="A Living room group becomes four linked controls for a lamp, the blinds, a speaker and the temperature.",
        endpoint="pages.index",
        link="Open Dashboards",
    ),
    Entry(
        version="0.581.0",
        key="studio-snap",
        tag="Control panels",
        title="See where a new tile will fit",
        body=(
            "Drag a wide music player to the edge of a row. It snaps inside the grid "
            "and shows which tiles will move to make space. Drop an entity directly "
            "onto a bound tile to review a replacement."
        ),
        where="Control panel editor → Screen settings → Auto-arrange tiles.",
        image="studio-snap.svg",
        alt="The music player takes two spaces on the right as a power reading moves to the next row.",
    ),
    Entry(
        version="0.581.0",
        key="studio-copy",
        tag="Control panels",
        title="Reuse a group of controls",
        body=(
            "Shift-click several tiles to move them together with the arrow keys. "
            "Copy them to another page and change which devices they control. "
            "The originals stay connected to their own devices."
        ),
        where="Right-click the selection to copy. On the next page, choose Paste tiles.",
        image="studio-copy.svg",
        alt="A selected pair of light and fan tiles is copied from Bedroom to Guest room.",
    ),
    Entry(
        version="0.581.0",
        key="studio-fit",
        tag="Displays",
        title="Fit a panel to another screen",
        body=(
            "Try a different screen size in the browser without changing your layout. "
            "When you’re ready, Fit to screen rearranges this page and puts extra "
            "tiles on new pages. One undo brings the original layout back."
        ),
        where="Control panel editor → Preview as, then Screen settings → Fit to screen.",
        image="studio-fit.svg",
        alt="The same controls arranged across a landscape screen and stacked on a portrait screen.",
    ),
    Entry(
        version="0.581.0",
        key="studio-hold",
        tag="Browser preview",
        title="Hold a tile for more controls",
        body=(
            "In Try panel, hold a dimmable light or tap its bottom handle to open "
            "a centred window. Adjust brightness and, if the light supports them, "
            "colour and warmth. Older display firmware can show these controls on a separate page."
        ),
        where="Control panel editor → Try panel. Tap outside the window to close it.",
        image="studio-hold.svg",
        alt="A window over a dimmed panel shows a reading lamp at 65 percent brightness with a warmth slider.",
    ),
    Entry(
        version="0.580.0",
        key="trmnl-button",
        tag="Displays",
        title="The TRMNL button goes to the next dashboard",
        body=(
            "A press on the button of a TRMNL display pointed at this server "
            "goes on to the next dashboard in its lineup. It used to bring the "
            "same one back. The Dashboards page also shows how often a TRMNL "
            "wakes, from its Refresh rate, and warns when a dashboard is sent "
            "more often than that."
        ),
        where="The button on a TRMNL display, and Dashboards.",
        image="trmnl-button.svg",
        alt="A press on the button of a TRMNL display moves it from the Morning dashboard to the next one, Weather.",
    ),
    Entry(
        version="0.580.0",
        key="history-time",
        tag="Widgets",
        title="History charts keep the real time",
        body=(
            "The Home Assistant, History chart spaces its points by when they "
            "were taken. A long stretch with no change, such as a night with no "
            "solar production, is drawn flat at its real width, up to the "
            "present. It used to be squeezed down to nothing."
        ),
        where="The Home Assistant, History widget.",
        image="history-time.svg",
        alt="A solar history chart rises through the day and then runs flat and wide through the night, instead of squeezing the night to nothing.",
    ),
    Entry(
        version="0.580.0",
        key="quiet-planned",
        tag="Displays",
        title="Quiet hours cover the next wake too",
        body=(
            "Sleep through quiet hours also holds back a wake that would land "
            "inside quiet hours. A display that sleeps a day at a time, with "
            "Sunday quiet all day, used to be told on Saturday to come back on "
            "Sunday. It now comes back on Monday."
        ),
        where="Sleep through quiet hours, on the display's page.",
        image="quiet-planned.svg",
        alt="A week of daily wakes where the wake that would land on a quiet Sunday is skipped and the display comes back on Monday.",
    ),
    Entry(
        version="0.580.0",
        key="lineup-fresh",
        tag="Send",
        title="A lineup draws each dashboard at its turn",
        body=(
            "A lineup with Ready for button presses off draws each dashboard "
            "again when its turn comes. It used to keep showing the first "
            "picture it drew. A battery display that wakes on the clock also "
            "wakes once, not twice, when the lineup changes at the same moment."
        ),
        where="A lineup's Ready for button presses setting.",
        image="lineup-fresh.svg",
        alt="A lineup of three dashboards taking turns, each drawn again when its turn comes, with the current one marked as drawn just now.",
    ),
    Entry(
        version="0.580.0",
        key="firmware-mark",
        tag="Status bar",
        title="The firmware mark is about this display",
        body=(
            "The firmware mark on the status bar shows only when the display "
            "the bar is sent to has a firmware update waiting. It used to show "
            "on every display whenever any one of them was behind."
        ),
        where="The status bar on a display.",
        image="firmware-mark.svg",
        alt="Two displays with status bars: the one on the newest firmware shows no mark, and the one on older firmware shows the firmware mark.",
    ),
    Entry(
        version="0.579.0",
        key="sticky-greys",
        tag="Experimental",
        title="The Sticky keeps its greys",
        body=(
            "A control panel on a reTerminal Sticky with the later display "
            "controller is printed in four greys, and stays that way when one "
            "part changes. It used to be cut to black and white there. Small "
            "changes are also quicker on every Sticky. Needs firmware 1.74.0."
        ),
        where="A control panel on a reTerminal Sticky.",
        image="sticky-greys.svg",
        alt="A small paper screen that was black and white keeps its four greys, with only the changed tile redrawn.",
    ),
    Entry(
        version="0.579.0",
        key="agent-tokens",
        tag="Agent",
        title="A token for each computer",
        body=(
            "The Agent page keeps a list of tokens, each with a name, when it "
            "was made and when it was last used. Add one for a second computer "
            "without touching the first, show one again to copy it, and revoke "
            "one while the others go on working. The token you have is listed "
            "as First token."
        ),
        where="Agent, under Access.",
        image="agent-tokens.svg",
        alt="The Agent page lists a token for each computer, each with its own Revoke button, and a button to add another.",
        endpoint="agent_page.index",
        link="Open the Agent page",
    ),
    Entry(
        version="0.579.0",
        key="slider-light",
        tag="Dashboards",
        title="A slider follows its light",
        body=(
            "A slider on a dashboard whose Entity is a light shows the light's "
            "brightness and moves when the light is changed somewhere else. It "
            "used to sit at 0. A fan, a cover and a media player work the same "
            "way, with their speed, position and volume."
        ),
        where="A slider's Entity, in the dashboard editor.",
        image="slider-light.svg",
        alt="A slider on a dashboard bound to a lamp sits at 60 per cent, the brightness of the lamp.",
    ),
    Entry(
        version="0.579.0",
        key="colour-wheel",
        tag="Experimental",
        title="A colour wheel, and a bar that counts as you drag",
        body=(
            "A control panel can have a round colour wheel for a light's hue "
            "and saturation. A level bar can move its number while the finger "
            "drags and send once on release, and rest while a separate switch "
            "is off. A playback bar can write its times under it. On a screen "
            "these need firmware 1.74.0."
        ),
        where="Ask an agent, or Scene JSON in a control panel's editor.",
        image="colour-wheel.svg",
        alt="A colour wheel on a touch screen with a finger choosing a colour, beside a brightness bar whose number follows the finger.",
    ),
    Entry(
        version="0.579.0",
        key="ha-language",
        tag="Widgets",
        title="Home Assistant dashboards in your language",
        body=(
            "The Home Assistant, Dashboard widget has a Language option. Pick "
            "one and the states, dates and built-in card text are captured in "
            "it, with numbers and dates to match, whatever language the "
            "token's user has saved."
        ),
        where="Language, under Advanced in the widget's options.",
        image="ha-language.svg",
        alt="A Home Assistant dashboard captured for a paper screen in German, chosen from a Language list.",
    ),
    Entry(
        version="0.579.0",
        key="opendisplay-tone",
        tag="Displays",
        title="Contrast and saturation for OpenDisplay tags",
        body=(
            "A tag sent through Home Assistant with Colour conversion set to "
            "Tesserae has Contrast and Saturation under Tone, and takes its "
            "palette profile's settings from the Calibrate page. A tag you "
            "have not touched is sent the same picture as before."
        ),
        where="Tone, on the tag's page.",
        image="opendisplay-tone.svg",
        alt="A small colour tag showing a picture, beside Contrast and Saturation sliders under Tone.",
    ),
    Entry(
        version="0.551.0",
        key="d1001-ota",
        tag="Experimental",
        title="The reTerminal D1001 updates itself",
        body=(
            "Seeed's 8 inch reTerminal D1001 is in the browser flasher, and from "
            "firmware 1.72.0 it takes updates over the air like the other screens. "
            "A D1001 that was flashed by hand needs one USB flash of 1.72.0 first."
        ),
        where="Settings, Firmware; or a screen's Automatic updates switch.",
        image="d1001-ota.svg",
        alt="An 8 inch touch screen takes a firmware update over Wi-Fi, a bar filling as it downloads.",
    ),
    Entry(
        version="0.551.0",
        key="sheet-restart",
        tag="Experimental",
        title="Restart a screen from its sheet",
        body=(
            "Pull down the sheet on a lit touch screen and there is a Restart key "
            "beside its name. The first tap asks, the second starts the screen "
            "afresh. The screen then tells the server how much memory it had just "
            "before, as one entry in Events and under Logs on its page. Needs "
            "firmware 1.72.0."
        ),
        where="The pull-down sheet on the screen.",
        image="sheet-restart.svg",
        alt="At the head of the screen's pull-down sheet, a Restart key turned red asks for a second tap.",
    ),
    Entry(
        version="0.551.0",
        key="live-30",
        tag="Experimental",
        title="Cameras at up to 30 a second",
        body=(
            "A camera on a control panel can play at up to 30 pictures a second, "
            'where 15 was the most: give the picture "live": 30 in Scene JSON. '
            "Each screen takes what it can show, about 30 on the D1001 with nothing "
            "over the camera. A camera now rests while the screen is dark or "
            "resting. Needs firmware 1.72.0."
        ),
        where="A picture in Scene JSON, in a control panel's editor.",
        image="live-30.svg",
        alt="A camera on a control panel plays at up to 30 pictures a second, a strip of frames behind it twice as close as before.",
    ),
    Entry(
        version="0.551.0",
        key="alert-away",
        tag="Experimental",
        title="An alert put away stays away",
        body=(
            "A banner such as Print finished no longer comes back each time the "
            "panel is sent again, or when the screen changes to another panel with "
            "the same alert. It shows again the next time its value goes off and "
            "on. Needs firmware 1.72.0."
        ),
        where="Alerts on a control panel.",
        image="alert-away.svg",
        alt="A banner tapped away on a touch screen stays away when the panel is sent again.",
    ),
    Entry(
        version="0.551.0",
        key="steadier-glass",
        tag="Experimental",
        title="Steadier on the glass",
        body=(
            "A long title rolls round at a reading pace, text keeps its size "
            "however many panels a screen goes through, and a swipe that starts on "
            "a light's tile no longer switches it. On the D1001 a page slides "
            "smoothly. The editor's preview draws as the screens do. Needs firmware "
            "1.72.0."
        ),
        where="Any control panel on a lit touch screen.",
        image="steadier.svg",
        alt="A touch screen whose long title rolls round slowly and whose lines keep their sizes after many panels.",
    ),
    Entry(
        version="0.547.0",
        key="graphs",
        tag="Experimental",
        title="Graphs with several lines",
        body=(
            "A graph on a control panel can draw several things from Home Assistant "
            "at once, each in its own colour as a line, a filled area, steps or "
            "bars, with scales, a grid and a key. A finger on the glass reads out "
            "each point. Pick the series and a time range from 6 hours to 30 days. "
            "Needs firmware 1.72.0."
        ),
        where="A graph's settings in a control panel's editor.",
        image="graphs.svg",
        alt="A graph on a touch screen with two series, a grid and a key, and a finger reading out one point.",
    ),
    Entry(
        version="0.547.0",
        key="show-when",
        tag="Experimental",
        title="Show a part only when it matters",
        body=(
            "Every part of a control panel has a Show when section: always, only "
            "while something in Home Assistant is on or in a given state, or hidden "
            "then. The preview can show the page either way without touching the "
            "house, and the layers mark each part that has a rule."
        ),
        where="Show when, in a part's settings in the editor.",
        image="show-when.svg",
        alt="A rule, show when the garage door is open, puts a tile on a control panel only while it holds.",
    ),
    Entry(
        version="0.547.0",
        key="convert",
        tag="Agent",
        title="Values shaped before they reach the screen",
        body=(
            "A control panel's sources can turn what they read into what the screen "
            "should say: a time as H:mm, minutes until a train, a number rounded or "
            "in another unit, text cut short, a list sorted and cut to a few. A "
            "text can count down to a time by itself between updates, with firmware "
            "1.72.0."
        ),
        where="Ask an agent, or the steps of a source in Scene JSON.",
        image="convert.svg",
        alt="A raw time from the house is turned into in 5 min before it reaches the screen, which counts it down by itself.",
    ),
    Entry(
        version="0.547.0",
        key="editor-warnings",
        tag="Experimental",
        title="The editor says what will not work",
        body=(
            "The control panel editor counts what will not draw or work as written: "
            "a misspelt key, an icon or a page that is not there. Pick a warning to "
            "go to its part, and many are fixed in a click. The preview can also be "
            "paused, so nothing moves while you work."
        ),
        where="The count in the control panel editor's top bar.",
        image="editor-warnings.svg",
        alt="The control panel editor counts two problems in its top bar and marks the part one of them names.",
    ),
    Entry(
        version="0.547.0",
        key="arrange",
        tag="Experimental",
        title="Arrange a panel by hand",
        body=(
            "A part dragged or sized snaps to the page's edges and middle, to the "
            "parts beside it and to even gaps, with guides to show it. Pick several "
            "with Shift or a box drawn round them, then line them up, space them "
            "evenly or match their sizes. On a grid page, drop a tile on another to "
            "swap them."
        ),
        where="A control panel's page, in the editor.",
        image="arrange.svg",
        alt="A part dragged on a control panel snaps into line with its neighbour, with a guide line and its place and size beside it.",
    ),
    Entry(
        version="0.547.0",
        key="sheet-touch",
        tag="Experimental",
        title="How firm a touch is, on the screen",
        body=(
            "The pull-down sheet on a lit touch screen has a Touch card: Light, "
            "Normal or Firm, and Show touches for a ring where the glass is "
            "touched. Both last over a restart. On a wide screen the sheet is laid "
            "out in two columns. Needs firmware 1.72.0."
        ),
        where="The pull-down sheet on the screen.",
        image="sheet-touch.svg",
        alt="The screen's pull-down sheet with a Touch card, Light, Normal or Firm, and a ring where the glass is touched.",
    ),
    Entry(
        version="0.532.0",
        key="picture-open",
        tag="Experimental",
        title="Tap a camera to open it",
        body=(
            "A picture on a control panel can open to the whole screen on a tap, "
            "and a tap anywhere puts it away. A camera goes on playing there. "
            "Tick it on the picture in the panel's editor. Needs firmware with "
            "the renderer that does it."
        ),
        where="A picture's settings in a control panel's editor.",
        image="picture-open.svg",
        alt="A small camera tile on a touch screen, tapped, becomes the whole screen.",
    ),
    Entry(
        version="0.532.0",
        key="doorbell",
        tag="Experimental",
        title="A doorbell that takes the screen",
        body=(
            "Add a doorbell picks three things: the bell or a person sensor, the "
            "camera to show, and a lock if you want one. While the bell is on, "
            "the camera has the whole screen, playing; a tap puts it away. With "
            "a lock there is a key to open the door, which asks first."
        ),
        where="Screen, Add a doorbell in a control panel's editor.",
        image="doorbell.svg",
        alt="The door camera across a whole touch screen, with the bell's name and a key to open the door.",
    ),
    Entry(
        version="0.532.0",
        key="share-code",
        tag="Experimental",
        title="Share a panel with a code",
        body=(
            "Share now shows a code to scan. Whoever scans it on the same network "
            "gets the panel's file, with nothing of your home in it. The link "
            "behind the code works for an hour and needs no login."
        ),
        where="Share, in a control panel's editor.",
        image="share-code.svg",
        alt="A square code is scanned by a phone, which gets a control panel's file.",
    ),
    Entry(
        version="0.529.0",
        key="agent-log",
        tag="Agent",
        title="A log of what your agent did",
        body=(
            "The Agent page keeps each build: every call the agent made, the "
            "notes you typed to it, and what it says it was asked and is doing. "
            "Above it are the numbers for the last 7 and 30 days: builds, calls, "
            "how many failed, time spent and a rough count of tokens. What the "
            "agent says needs tesserae-mcp 0.24.0 or later."
        ),
        where="Agent, in the sidebar: Numbers and Log.",
        image="agent-log.svg",
        alt="A log of one build with the agent's lines, a note from you and the numbers beside it.",
        endpoint="agent_page.index",
        link="Open Agent",
    ),
    Entry(
        version="0.529.0",
        key="panel-share",
        tag="Experimental",
        title="Share a control panel",
        body=(
            "A control panel can be saved as a file and added to somebody "
            "else's screen. Nothing of your home is in the file: each light, "
            "sensor and camera is replaced by a stand-in, and whoever adds it "
            "picks their own for each. Uploaded pictures go only if you tick them."
        ),
        where="Share, in a control panel's editor.",
        image="panel-share.svg",
        alt="A control panel goes out as a file and is added to another screen with that home's own light.",
    ),
    Entry(
        version="0.529.0",
        key="agent-follow",
        tag="Agent",
        title="Watch an agent build a control panel",
        body=(
            "When an agent builds a control panel, the note in the corner names "
            "it and takes you to its editor, as it does for a dashboard. The "
            "editor shows each save as it lands and goes with the agent when it "
            "starts another panel."
        ),
        where="Any page, while an agent is at work.",
        image="agent-follow.svg",
        alt="A note says the agent is writing a control panel, and the editor behind it shows the panel.",
    ),
    Entry(
        version="0.529.0",
        key="demo-touches",
        tag="Experimental",
        title="Film a touch screen with no hand in the shot",
        body=(
            "Demo, in a control panel's editor, presses the real screen for you: "
            "click the preview and the screen is pressed, or write a short script "
            "of taps, holds and swipes with their times and play it. A ring shows "
            "where each press lands. The presses are real, so it is on for an "
            "hour at a time, and it needs firmware that plays them."
        ),
        where="Demo, in a control panel's editor.",
        image="demo-touches.svg",
        alt="A script of timed presses is played on a touch screen, with a ring where one lands.",
    ),
    Entry(
        version="0.519.0",
        key="panels",
        tag="Experimental",
        title="Several control panels",
        body=(
            "A touch screen can have several control panels, each with its own "
            "name and picture on the Dashboards page. Put one on the screen with "
            "a click, or give the screen a timetable: one panel for the day, "
            "another for the evening, its dashboards overnight."
        ),
        where="Dashboards, New dashboard, Control panel.",
        image="panels.svg",
        alt="Three control panels under one display, each with a time of day beside it.",
        endpoint="pages.index",
        link="Open Dashboards",
    ),
    Entry(
        version="0.519.0",
        key="sent",
        tag="Experimental",
        title="Pictures over a panel",
        body=(
            "Something sent to a screen that is drawing a control panel is shown "
            "over it on the whole glass, then the panel comes back. Each panel "
            "says how long it stays and whether a tap, a double tap or only the "
            "clock puts it away."
        ),
        where="Send, and Screen in a panel's editor.",
        image="sent.svg",
        alt="A photo covering a control panel, with a timer and a tap to close it.",
    ),
    Entry(
        version="0.519.0",
        key="send-pan",
        tag="Send",
        title="Hold and pan on Send",
        body=(
            "Hold for keeps what you send by hand on the display for as long as "
            "you pick, before its lineup takes over again. With Fill, drag the "
            "picture in the live preview to choose which part is shown."
        ),
        where="Send.",
        image="send-pan.svg",
        alt="A wide photo with a frame over part of it and arrows showing it can be dragged.",
        endpoint="send.index",
        link="Open Send",
    ),
    Entry(
        version="0.519.0",
        key="buttons",
        tag="Experimental",
        title="Buttons with jobs",
        body=(
            "On a control panel the screen's own buttons can turn to a page of "
            "your choosing or switch something in Home Assistant. Left alone "
            "they still turn the page. Needs firmware that reads them."
        ),
        where="Screen, Buttons in a panel's editor.",
        image="buttons.svg",
        alt="A screen with three buttons on its edge, each with a job beside it.",
    ),
    Entry(
        version="0.517.0",
        key="agent",
        tag="Agent",
        title="Build a dashboard by asking",
        body=(
            "Connecting an AI agent is now three steps on a page of its own, with "
            "the text to paste written for Claude Code, Claude Desktop, Codex, "
            "Gemini CLI, Kimi Code, Cursor, VS Code, Windsurf and OpenCode. "
            "Describe a dashboard and the agent lays it out, checks its own "
            "preview and sends it to a panel."
        ),
        where="Agent, in the sidebar.",
        image="agent.svg",
        alt="A typed request on the left becomes a dashboard on a panel on the right.",
        endpoint="agent_page.index",
        link="Connect an agent",
    ),
    Entry(
        version="0.517.0",
        key="starters",
        tag="Dashboards",
        title="Starter dashboards",
        body=(
            "Six ready-made dashboards ship with the server: Weather Now, Weather "
            "Today, Week, Agenda Today, TODO and APOD. Choosing one shows a "
            "preview first, and nothing is added until you confirm."
        ),
        where="Dashboards, then Starter dashboards.",
        image="starters.svg",
        alt="Six small dashboards in a grid, one of them picked.",
        endpoint="pages.index",
        link="Open Dashboards",
    ),
    Entry(
        version="0.517.0",
        key="status-bar",
        tag="Status bar",
        title="A status bar that takes less room",
        body=(
            "The status bar can stand down the side as a column, be Compact or "
            "Slim, or be drawn over the dashboard so the cells keep the whole "
            "panel. Small panels that were refused a status bar now get one."
        ),
        where="A dashboard's status bar settings: Orientation, Height, Draw over the dashboard.",
        image="status-bar.svg",
        alt="A wide panel with its status bar standing as a narrow column on the left.",
    ),
    Entry(
        version="0.517.0",
        key="wake",
        tag="Changed",
        title="A display's wake interval is set on the display",
        body=(
            "A dashboard no longer carries a wake-up interval of its own. Each "
            "display keeps one interval, and a dashboard's Refresh settings list "
            "the displays it is on with how often each wakes. A display that a "
            "dashboard had been holding asleep for longer keeps that longer sleep."
        ),
        where="A display's own page, and the Wake column on Dashboards.",
        image="wake.svg",
        alt="One dashboard on two displays, each with its own wake interval.",
    ),
    Entry(
        version="0.517.0",
        key="native",
        tag="Experimental",
        title="Native screens",
        body=(
            "A touch screen can draw its own page instead of showing a rendered "
            "dashboard, so a tap answers in a fraction of a second. It needs "
            "firmware with the native screen built in, and is off until you turn "
            "it on."
        ),
        where="Settings, System, Features.",
        image="native.svg",
        alt="A touch screen with tiles for a light, a thermostat and a player.",
    ),
)


def _batch(current: str) -> list[Entry]:
    """The newest release's entries, among releases no newer than ``current``."""
    usable = [e for e in ENTRIES if is_strictly_newer(e.version, current) is False]
    if not usable:
        return []
    top = max(parse_version(e.version) or () for e in usable)
    return [e for e in usable if parse_version(e.version) == top]


def pending(settings: SettingsStore, current: str) -> list[Entry]:
    """Entries the operator has not been shown, newest release first."""
    if parse_version(current) is None:
        # A build whose version is not plain X.Y.Z cannot be placed.
        return []
    app_section = settings.get_section("app")
    if app_section.get(OFF_KEY):
        return []
    seen = str(app_section.get(SEEN_KEY) or "")
    if parse_version(seen) is None:
        return _batch(current)
    return [
        e
        for e in ENTRIES
        if is_strictly_newer(e.version, seen) is True
        and is_strictly_newer(e.version, current) is False
    ]


def mark_seen(settings: SettingsStore, current: str) -> None:
    """Record that everything up to ``current`` has been shown."""
    if parse_version(current) is None:
        return
    if str(settings.get_section("app").get(SEEN_KEY) or "") != current:
        settings.patch_section("app", {SEEN_KEY: current})


def mark_new_install(settings: SettingsStore, current: str) -> None:
    """Called when the setup wizard is opened: an install being set up has no
    earlier version to compare with, so nothing here is news to it."""
    if parse_version(str(settings.get_section("app").get(SEEN_KEY) or "")) is None:
        mark_seen(settings, current)


def is_off(settings: SettingsStore) -> bool:
    return bool(settings.get_section("app").get(OFF_KEY))


def for_shell(settings: SettingsStore | None, current: str, *, onboarded: bool) -> list[Entry]:
    """What the admin shell should raise on this request, or nothing.

    Only on a page a person asked for (a GET), only once setup is done, and
    never over the wizard. ``?whats-new=1`` shows the newest release again.
    """
    if settings is None or request.method != "GET" or not onboarded:
        return []
    if request.blueprint in ("onboarding", "whats_new"):
        return []
    try:
        if request.args.get(FORCE_ARG) == "1":
            return _batch(current)
        return pending(settings, current) if AUTOSHOW else []
    except Exception:
        # A dialog about news is never worth failing a page over.
        return []


def _settings() -> SettingsStore:
    store: SettingsStore = current_app.config["SETTINGS_STORE"]
    return store


def _version() -> str:
    return str(current_app.config.get("APP_VERSION") or "")


@bp.post("/seen")
def seen() -> Response:
    """The dialog was closed. ``again=0`` also turns it off for later updates;
    ``again=1`` turns it back on. Sent by static/whats-new.js."""
    settings = _settings()
    mark_seen(settings, _version())
    # With no script the dialog's own form posts here, carrying the page to
    # go back to; an unticked box is then simply absent.
    nxt = str(request.form.get("next") or "")
    again = request.form.get("again")
    if nxt:
        again = "1" if again else "0"
    if again in ("0", "1"):
        want_off = again == "0"
        if is_off(settings) != want_off:
            settings.patch_section("app", {OFF_KEY: want_off})
    if local_return_path(nxt):
        return redirect(request.script_root + nxt)
    return Response(status=204)


@bp.post("/setting")
def setting() -> Response:
    """The switch under Settings, System: show the dialog after an update, or
    do not. A checkbox absent from the form means unchecked."""
    show = request.form.get("show") in ("1", "true", "on")
    _settings().patch_section("app", {OFF_KEY: not show})
    flash(
        "What's new is shown after each update."
        if show
        else "What's new stays closed after an update. This page still links to it.",
        "ok",
    )
    return redirect(url_for("auth.settings_area", area="system") + "#whats-new")


def _survey_eligible(display_count: int) -> bool:
    """Keep the age and display count out of the invitation."""
    if display_count >= 2:
        return True

    from app import install_id, sponsor_prompt

    root = current_app.config.get("DATA_ROOT")
    meta = install_id.read_metadata(Path(root)) if root else None
    return sponsor_prompt.install_age_days((meta or {}).get("created_at", "")) > 60


def template_context(
    entries: list[Entry], current: str, *, display_count: int = 0
) -> dict[str, Any] | None:
    """The dialog's data for the base template, or None for no dialog. Its
    title names the running version: entries from more than one release can
    be pending at once, and that is the version the operator updated to."""
    if not entries:
        return None
    from app import sponsor_prompt

    context: dict[str, Any] = {"entries": entries, "version": current, "show_survey": False}
    try:
        settings = _settings().get_section("app")
        context["support_dismissed"] = bool(settings.get(sponsor_prompt.DISMISSED_KEY))
        # Tie this invitation to one release. The existing seen marker also
        # suppresses it on manual reopens and on later upgrades.
        if (
            any(e.version == SURVEY_VERSION for e in entries)
            and not settings.get(OFF_KEY)
            and is_strictly_newer(SURVEY_VERSION, str(settings.get(SEEN_KEY) or "0.0.0"))
        ):
            context["show_survey"] = _survey_eligible(display_count)
    except (OSError, ValueError, OverflowError, TypeError):
        # Optional metadata should never prevent the admin page from opening.
        pass
    return context


def register(app: Flask) -> None:
    app.register_blueprint(bp)
