# Companion native screen previews

A native screen draws its own interface. The last image the server sent may
be missing or belong to an earlier dashboard. Companion can preview the first
page of the active panel with recent data, even on a display that has never
received a frame.

The display handles navigation locally. The preview cannot show which page
someone selected or whether a temporary picture covers it. Requesting a
preview leaves the display and its delivery history alone.

## Request a preview

1. Use a paired token with both `devices:read` and `dashboards:read`.
   Check that the server advertises `previews`.
2. Read `GET /api/app/v1/devices`. When Native Screens is enabled for a
   display and the renderer is available, its `native_preview` object gives
   the logical `width` and `height` in pixels and an opaque `revision`.
3. Request `GET /api/app/v1/devices/{device_id}/native-preview?revision={revision}`
   with the same bearer token. The server returns a PNG with an `ETag`.

The server can reuse the image for 15 seconds. Values can change without a
configuration change, so revalidate with `If-None-Match` even when the revision
stays the same. A `304` means the cached image is still current.

On a `404`, refresh the device list before retrying. The panel may have
changed, native mode may be off, or rendering may have failed. While
`native_preview` is present, keep the last delivered frame separate from
the native preview. Clients that use only `/devices/{device_id}/preview`
continue to see the same frame history.
