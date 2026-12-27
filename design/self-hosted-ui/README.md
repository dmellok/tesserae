# Tesserae self-hosted UI review

Open [the audit](audit.html) or [the prototype](index.html) directly in a browser. Keep this directory inside the checkout. It uses local Tesserae fonts, icons and branding from the project. No server, account or build step is required.

The audit contains nine visual comparisons and 23 prioritised findings. Each finding includes evidence, a recommendation and an acceptance check. [The capture log](coverage.csv) records the initial route sweep. Separate editor and selection tests are described in the audit.

## Implemented interface

See the [application consistency review](audit.html#implementation) and its [browser coverage](implementation/coverage.csv). This pass covers 13 empty or setup states and 56 populated routes and variants at four widths. Sample canvas IDs are replaced by `{sample-id}` in the log.

These screenshots show the running self-hosted app with sample data. In Paper, Displays and Dashboards each remember their own grid or list preference. In a dashboard row, edit its name and refresh rate or follow a linked display to its timing settings. Use **Manage** on Dashboards for the full dashboard manager.

[Dashboard list](implementation/dashboard-list.jpg) · [Display list](implementation/display-list.jpg) · [Light sidebar](implementation/sidebar-light.jpg) · [Dark sidebar](implementation/sidebar-dark.jpg)

## Prototype list views

Open the [display list](index.html#displays/list) or [dashboard list](index.html#dashboards/list). The **Grid** and **List** buttons keep separate choices for each section during the demo. On phones, use the two icons above the rows.

[Mobile display list](after/new390displayslist.jpg) · [Mobile dashboard list](after/new390dashboardslist.jpg)

## Try the prototype

- Select **Needs attention** and open the Office display. Check the last confirmed image and battery guidance.
- From **Kitchen**, select **Send**. Tick **Living room** and untick **Kitchen**. The preview follows Living room. Choose **Note**, enter a message, send and simulate a check-in. The home view updates.
- Open **Lineups** and assign **Night mode** to Kitchen. Enable its schedule and check the summary before saving.
- Open **Try first run** from the sidebar or **More** on mobile. Pair a sample display and send the starter clock.

All prototype actions are simulated in the current tab. Reloading resets the demo. The audit records the self-hosted web interface at commit `800a0d86`, before the implementation.
