Mastering Scheduling
====================

This howto is about how the server knows when to wake up the client
for the next dashboard.

To start, recall the basic flow: the client powers on (or wakes up),
asks the server for a new dashboard, downloads it if available and
then sends the status. The server replies to this status message and
sends the sleep interval the client should use. The client then
switches to deep sleep.

The core takeaway is: the server schedules the next wake up of the
client.

Tesserae is very powerful and supports a number of attributes that
influence the calculation of the sleep interval. The following
sections take a look at the details.


Hardware Based Scheduling
-------------------------

Every device (also called display or panel) has a "Sleep interval"
setting.

![](../screenshots/howtos/device-sleep-interval.png)

This setting is a ceiling, i.e. it is the *maximum sleep time* of the
display. Without any other settings, this is the basic recurring wake up
interval of the client.

**Use case**: picks up any new content that is available, e.g. a random
image pushed by the user or a dashboard pushed by HA.


Content Based Scheduling
------------------------

While dashboards describe the layout of the content, a *lineup*
describes how often dashboards are rendered and pushed. You normally
link a dashboard to a lineup. In its simplest case, the lineup only
has a single dashboard, but it could also contain multiple dashboards
that are rendered in order.

Lineup configuration is very powerful. It supports a time-table,
intervals and how long each dashboard is active in case there are more
than one dashboard. A priority setting allows to activate multiple
lineups and prioritize one over the other.

Tesserae's scheduler takes the active lineups and the configured sleep
interval of the device into account and calculates the next wake
up. Next wake up is about a minute after the scheduled change to make
sure the dashboard is ready. Since the sleep interval is a ceiling,
the device never sleeps longer even if the content doesn't change
(with one exception, see the section about quiet hours below).

As an example, the device uses a sleep-interval of six hours and a lineup
interval of four hours. In this case, the device wakes up every four hours.

In contrast, if the sleep-interval is four hours and the content interval
is six hours, the cadence is different: the panel wakes up at 4 (due to
the sleep-interval), at 6 (content change), at 10 (sleep interval), at
12 (content change) and so on.

The takeaway here is: the sleep-interval should normally be longer
than the content update interval. There is one exception to this rule:
if you have content updates that are not part of a lineup (random
pushes from user side or HA, so not planable), make sure that the
panel picks them up in a timely fashion.

Another source of content driven updates are widgets that declare when
their data changes next (a meeting ending, a countdown reaching
zero). This pulls the wake earlier in the same way as described above
for lineups.


User Driven Updates
-------------------

Besides scheduled wake-ups panels with buttons or touch support also
leave deep-sleep on button presses and/or taps/swipes. In this case, the
panel sends the button (or tap coordinates) to the server and Tesserae
decides what to do. This is configurable in the "Controls" section of
the device:

![](../screenshots/howtos/device-controls-buttons.png)

One option is to link the buttons directly to a dashboard. In this
case the server renders the dashboard on the fly and sends it to the
panel. This workflow drains battery faster than a planned and
pre-rendered dashboard, since the panel is longer awake. Power
consumption is mainly driven by the active time of the panel.

If you have a lineup and link buttons to "left" or "right", Tesserae
will cycle the list of dashboards backward or forward. This normally
does not trigger a render, since the (pre) rendering interval is
defined as part of the lineup configuration ("Ready for button
presses" with a default of every 15 minutes). The content the dashboard
receives is at most that old.

For truly current content set the update policy to "when requested".
Combined with the lineup configuration "by-hand", the lineup serves
as a collection of dashboards fully under user control.

![](../screenshots/howtos/lineups-by_hand-when_requested.png)

Note that user driven updates can be used independently from hardware
and content driven updates.


Quiet Hours
-----------

In *Settings->Server->Quiet hours* you can define "quiet
hours". During quiet hours, the server does not send *automated*
updates, e.g. from a lineup, webhooks or HA. Each device can override
the quiet hours of the server individually. Be careful using this
feature, because it prevents a single globally configurable setting.

Quiet hours don't replace the time-table of a lineup. They are an
additional gate, so a render and push only takes place if the lineup
is running *and* the timepoint is not within the quiet hours.

During quiet hours, the display checks in on its normal
schedule. Activating the switch "sleep through quiet hours" prevents
the wake up and the sleep time is stretched to the end of the quiet
hours (plus 30s, capped at 6 days). Activating this switch makes sense
for fully automated panels that don't expect any manual sends.

A cycle step or interval send is delivered once when quiet hours
end. A daily send that lands inside quiet hours is dropped. So a daily
send at 08:00 with quiet hours from 22:00-08:00 will never be sent.


Tweaks
------

Tesserae offers a number of tweaks to fine-tune scheduling. Most
importantly is the "Smart Sync (JIT)"-switch ("just in time") which
you will find in Dashboards->Dashboard->"Edit lineup":

![](../screenshots/howtos/dashboard-lineup-edit.png)

If JIT is active, the server renders content as the name says just in
time for the next client wake up. This only applies to interval
lineups and is on by default for new lineups for displays that
actually sleep.  Sends at fixed time-points are not affected by the
switch. Smart sync might not be important for content that changes
once a day, but e.g. weather data or calendar entries are volatile and
this switch helps in sending current data to the panel.

For JIT to work the server needs historic data of the panel wake ups,
so this will only work after a certain run-in period. Until then, the
server renders on the interval.

Another tweak is the "Wake on the clock" switch available in the
device configuration (Device->Schedule).  Interval based sleeping will
usually start when configured. With wake on the clock activated, the
interval is respected but synchronized with the corresponding wall
clock intervals (e.g. a one hour interval will then trigger wake ups
at full hours). The dialog also has an option for an offset (called
anchor).

![](../screenshots/howtos/device-sleep-interval-grid.png)

Alternatively, you can define explicit time points. In this mode, the
sleep interval for the device is completely ignored.

Grid points that fall within the quiet hours are skipped.

