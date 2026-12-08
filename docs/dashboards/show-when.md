# Show a tile only when something is true

A tile on a grid dashboard can show its widget only some of the time: when a
door is open, in the morning, on weekdays, or only on one display. While the
rules don't hold, the tile shows another widget in the same space, or nothing.
The layout keeps its shape either way.

## Add a rule

1. Open the dashboard in the editor and go to **Widgets**.
2. Open the tile's row, then open **Show when**.
3. Change **Show this tile** from *always* to *only when…*.
4. Pick what to check and fill in the rest of the sentence.

The rules save as you go. A rule that isn't finished yet (an entity not picked,
a missing time) is not saved, and the line under the rules says why.

| Check | Reads like | Notes |
| --- | --- | --- |
| A Home Assistant entity | when *Front door* *its state* *is* *open* | Compare the state, or one of its attributes. *is* and *is not* compare text and ignore case; *is above* and *is below* compare numbers. |
| The time | when the time is between *07:00* and *09:00* | Local time from Settings. The start minute counts, the end minute doesn't. A start later than the end runs past midnight (22:00 to 06:00). |
| The day | when the day is *Mon Tue Wed Thu Fri* | **Weekdays** and **Weekend** fill the days in one go. |
| The display | when the display is one of *Kitchen panel* | The display the picture is drawn for. |

With more than one rule, choose whether **all** of them or **any** of them must
be true.

## What shows otherwise

**Otherwise show** picks what the tile shows while its rules don't hold:

- *nothing* leaves the space blank in the dashboard's background;
- a widget shows that widget in the same space. Its main settings are listed
  under it; everything else uses the widget's defaults.

## Seeing both versions

Tiles with rules carry a small **rule** tag on the editor's preview.
**Preview** under the rules switches every ruled tile on the preview between
*Live* (what the display would show now), *Shown* and *Otherwise*. Displays
always get the live answer.

## When a display changes

When a rule changes its answer (the door opens, 07:00 passes), displays already
showing the dashboard get a fresh picture. With Home Assistant's event
connection working this happens within a couple of seconds; otherwise at the
next check, every 30 seconds. A display that is asleep sees the change when it
next wakes, as with any other update.

## If Home Assistant can't be read

An entity rule is false while Home Assistant can't be reached, when the entity
or attribute doesn't exist, or when *is above* / *is below* meets a reading
that isn't a number. The tile then shows its *otherwise* content. The server
log says which entity it couldn't read, once.

## Export, import and copies

Rules go with the dashboard when you export it, duplicate it, or move a widget
to another tile. A rule that names a display is kept on export, but on another
server it matches no display until you change it there.
