# Companion Bluetooth status observations

Companion reads a display's mode, battery percentage and firmware over an authenticated Bluetooth connection.
It sends the readings to its paired server.

Settings shows the last confirmed mode. Newer phone readings update the battery
and firmware fields, with their Bluetooth source and collection time.

## Reporting a reading

Before sending a reading, check:

- The server advertises `device_mode_observations` for mode readings.
- It also advertises `device_status_observations` for optional battery and firmware readings.
- The paired Companion token has `device_setup:write`.
- The display is registered.

Send `PUT /api/app/v1/devices/{device_id}/mode-observation` with a JSON body:

```json
{
  "mode": "bluetooth",
  "observed_at": "2026-01-02T03:04:05Z",
  "source": "ios_ble",
  "battery": {"percent": 65, "observed_at": "2026-01-02T03:04:06Z"},
  "firmware": {"version": "0.9.11", "observed_at": "2026-01-02T03:04:05Z"}
}
```

Success returns `204`. Readings must meet these rules:

| Field | Rule |
| --- | --- |
| Mode | `bluetooth` or `wifi` |
| Each timestamp | RFC 3339 with a timezone; no more than five minutes in the future |
| `source` | Client-defined identifier, 1 to 32 ASCII characters; matches `[a-z][a-z0-9_]{0,31}` |
| Battery percentage | Integer from 0 to 100 |
| Firmware | Nonempty version string, at most 128 characters, without control characters |

After the initial lowercase letter, the source can contain lowercase letters, digits or underscores.

iOS uses `ios_ble`. Other clients can use `android_ble` or `web_ble` without a server update.

The server saves and returns the original identifier.

Each reading uses its own observation time. A delayed retry cannot replace a
newer value; leaving out a reading keeps the saved one.

`GET /api/app/v1/devices` includes the saved `mode_observation`
for clients with `devices:read`.

## Meaning of the displayed status

Settings uses a newer Wi-Fi heartbeat reading over an older Bluetooth reading.
The last-confirmed mode appears only after a valid observation.

Reports do not change heartbeat freshness, reachability or configured transport.
Quiet hours and push scheduling stay unchanged.

A successful report means the server saved the reading. It sends no command to the display.

## Choosing frames or a native panel

On self-hosted servers advertising `device_display_mode`, Companion can
choose what a reTerminal E1003 or Sticky draws. This setting leaves Wi-Fi
and Bluetooth delivery unchanged. It applies to one registered display.

Use a Companion bearer token with `devices:read` and `dashboards:read`.
`GET /api/app/v1/devices/{device_id}/display-mode` returns the saved selection.

```json
{
  "device_id": "paper",
  "mode": "frames",
  "can_enable_native": true,
  "unavailable_reason": null,
  "panel_name": "Morning"
}
```

With `device_setup:write`, send `PUT` to the same path with
`{"mode":"native"}` or `{"mode":"frames"}`. Check the token's current
scopes with `GET /api/app/v1/session`. An operator can grant setup access
to an older pairing under **Settings → Companion**.

Success returns the same shape with the saved mode. The display picks it up
on its next Wi-Fi heartbeat. Selecting frames keeps the panel, its content
and timetable. This remains possible if firmware support is unknown or the
Native screens experiment has been turned off.

Only offer native mode when `can_enable_native` is true. A display with
`unsupported_device` rejects both selections. If a write returns
`409 native_unavailable`, repeat the GET to check `unavailable_reason`.

| Reason | What to check |
| --- | --- |
| `unsupported_device` | The display must support switching between both modes. |
| `feature_disabled` | Enable Native screens under the server's experiments. |
| `firmware_unknown` | Wait for a Wi-Fi heartbeat with a firmware version after server startup. |
| `unsupported_firmware` | Use firmware 1.69.0 or later that advertises native support. |
| `no_panel` | Save the selected panel in the web editor. The demo alone is insufficient. |
