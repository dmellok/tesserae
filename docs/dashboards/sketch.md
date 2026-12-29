# Sketch a dashboard

Open **Dashboards → Sketch** to try a layout before you connect a display.
You can also open Sketch in the grid editor. It starts a new dashboard at
the current display size and leaves the open dashboard alone.

![Sketch showing a sample weather report, clock and agenda before the next edit](../screenshots/tour/sketch.png)

## Start with a few words

1. Type **Weather, clock and agenda** and choose **Preview**. Or try **Morning**, **Home** or **Commute**.
2. Ask for **Make the clock larger and add sunrise**. You can also click a widget name beneath the preview to feature it, or use **×** to remove it.
3. Try **Dark grid** or change the style, colour and display size yourself. **Undo** steps back through up to 20 changes in this tab.
4. Give it a name and choose **Create dashboard**. This opens an editable grid with no linked displays or schedules. Configure any data sources, check the preview, then choose where to send it.

Sketch starts with sample data. **Use live data** asks the widgets to use their configured sources. Some need a location, a calendar or other settings first. Samples are never saved as your data.

Local mode recognises English widget names and keywords. A list of names replaces the selection. Use **add**, **remove** or **make … larger** to revise it. Choose **Add widget** to see which of the supported widgets are enabled. Each sketch holds up to six different widgets.

## Connect Home Assistant

With Home Assistant connected, open **Home Assistant entities** to choose up to eight readings for the Home status widget. Search by name or entity ID. These choices stay out of the AI request.

For free-form requests, set up a [Home Assistant AI Task](https://www.home-assistant.io/integrations/ai_task/) that can generate data. Reload Tesserae and select the task in place of **Local · keywords**. Try asking for a bedside display that will tell you whether to take an umbrella tomorrow.

Each AI preview sends your request, display dimensions, available widget names and current layout choices to the provider configured in Home Assistant. Anything you type goes with the request. Provider charges may apply. Sketch leaves out entity selections, readings and widget settings. The model chooses widgets and presentation from a fixed list. It cannot save, push a display or run a device action.

Use the layout controls or **Undo** to refine a suggestion without another AI request. You can switch back to local mode at any time.
