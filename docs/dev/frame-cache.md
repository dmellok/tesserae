# Frame-cache collections (contract)

The server renders frames; firmware stores and plays them locally.
The device wakes, reads its card, paints the frame, then turns off the radio.
Frames are identified by content hashes.

This extends the [deck cache](client-protocol.md#deck-cache-sync-on-device-frame-cache)
to other features, starting with offline photo albums (discussion #177).
Decks will become another producer: a feature that supplies frames to the cache.
The design follows [protocol-v2-touch.md §B3](../protocol-v2-touch.md).
Everything here is optional:
a client that never advertises the capability sees no change on any endpoint.

Slice 1 is implemented:

- Albums use the paged `/collection` manifest and frame endpoints.
- Devices advertise the `frame_cache` capability.
- `/status` carries a `collection` envelope and accepts playback reports shown on the Devices card.
- A Gallery folder's "Use as offline album" action creates an album.
- tesserae-device-firmware v1.12.0 and later handles SD storage and offline playback.

## Design split

- The shared cache owns: capability, the collection manifest (frame id,
  digest, byte size, cache eligibility, order), content-addressed frame fetch,
  the capacity budget, and version/orphan handling. It understands *frames*, not
  navigation or shuffle.
- Each producer owns an opaque `producer` object in the manifest (a Deck's
  link graph, an album's playback settings). The cache never parses it; firmware
  routes it to the matching producer module.

## Relationship to the deck cache (v1 compatibility)

The deck cache (`deck_cache` capability, `GET /deck`, `GET /deck/frame/<digest>`)
is unchanged and keeps working. In the first slice a capable client advertises
**both** capabilities; the server offers the new collection endpoint only when
`frame_cache` is present, and keeps using `deck_cache` / `/deck` for Decks. Decks
can migrate to be a `collection` producer later (`kind: "deck"`, links in the
`producer` object) without a capability change.

## Capability

Advertised in the `/register` and every `/status` body, **only while the storage
is present and usable** (current-state per heartbeat, not sticky, same rule as
`deck_cache`):

```json
{
  "frame_cache": { "schema": 1, "capacity_bytes": 67108864, "max_frames": 32 },
  "deck_cache":  { "schema": 1, "capacity_bytes": 67108864 }
}
```

- `capacity_bytes` is the storage budget the server plans against.
- `max_frames` is the firmware's hard cap on cached frames for this slice. The
  server never puts more than this many `cache: true` frames in a page.

## Heartbeat: active collection

When a collection is bound to the device and `frame_cache` was advertised on that
beat, the `/status` response carries:

```json
{ "collection": { "id": "album:kitchen", "kind": "album", "version": "a1b2c3d4e5f60718" } }
```

Absent means no collection is active (drop local playback state). This coexists
with the existing `deck` envelope; a device may run a deck (old path) or a
collection (new path), and slice 1 is **one active producer per device**.

## Collection manifest

```
GET /api/v1/device/<device_id>/collection      (Bearer device token)
→ 200 manifest   ·   204 no collection bound   ·   503 still rendering, retry
```

```json
{
  "schema": 1,
  "collection_id": "album:kitchen",
  "kind": "album",
  "version": "a1b2c3d4e5f60718",
  "total_frames": 127,
  "cursor": null,
  "next_cursor": "opaque-version-bound-cursor",
  "frames": [
    {
      "frame_id": "photo:7f8c",
      "position": 0,
      "digest": "0f1e2d3c4b5a6978",
      "bytes": 960000,
      "ttl_s": 0,
      "cache": true,
      "url": "/api/v1/device/<device_id>/collection/frame/0f1e2d3c4b5a6978"
    }
  ],
  "producer": {
    "album": { "playback": { "mode": "shuffle", "interval_s": 1800, "repeat": "reshuffle" } }
  }
}
```

Per-frame fields (the shared primitive):

- `frame_id`: stable producer id for the frame (survives re-render). Distinct
  from `digest`, which changes when the rendered bytes change.
- `position`: stable total-order index (0-based) across the whole collection,
  not just this page. It is also the **capacity priority**: the server keeps the
  lowest-`position` frames that fit the budget. Producers assign it meaningfully
  (an album by playback order; a Deck by ring distance from home). The shared
  cache never computes it.
- `digest`: `sha256(frame bytes)[:16]`, content address; also the fetch path
  and `ETag`.
- `bytes`: on-disk artifact size, for the budget.
- `ttl_s`: 0 = no expiry (photos); >0 = re-fetch after this age (live content).
- `cache`: `false` when the frame overflowed the capacity budget; firmware
  fetches it on demand instead of caching it.
- `url`: content-addressed fetch path (below).

### Still rendering (`503`)

The server renders an album's frames the first time a manifest is asked for:
after the album is made or edited, and after a server restart. That takes from
a fraction of a second to several seconds a frame, depending on the server and
the panel. The request waits up to **8 seconds** for it. If the frames are
ready by then, the answer is the `200` manifest above. If not:

```
HTTP/1.1 503 Service Unavailable
Retry-After: 12

{ "status": 503, "error": "collection frames are still rendering; retry shortly",
  "retry_after_s": 12, "rendered": 2, "total_frames": 5 }
```

- Rendering carries on after the answer, so a later request finds it done.
- `Retry-After` (and `retry_after_s`, the same number) is the server's estimate
  of the seconds left, between 2 and 60. A client may retry in the same wake or
  leave it to its next one; asking again early does no harm and starts no
  second render.
- A client that treats any non-`200` as "manifest fetch failed, try again next
  wake" needs no change: that is the right handling.
- The server never answers `200` with only the frames that are ready. `version`
  does not move as frames are rendered, so a client that synced a partial
  manifest would not be told to fetch the rest.
- Use a request timeout of at least 15 seconds. A server older than this
  section holds the request until every frame is rendered, however long that
  takes, and keeps rendering if the client gives up, so there too the next
  attempt succeeds.

### Paging

`total_frames` is the full count. Responses are paged: a page carries at most
**64** frame entries, chosen so any page fits constrained firmware receive
buffers (the ESP32 REST client reads at most 32 KiB per response body; a large
album in one page would truncate before the parser ever saw the cacheable
frames). Slice 1 firmware consumes a single page and enforces
`max_frames == 32`; because the page size exceeds `max_frames`, every
`cache: true` frame is always on page one. Firmware advertising `max_frames`
above the page size must walk the cursor chain.

- `cursor` is the page you requested (`null` for the first page); pass
  `?cursor=<next_cursor>` to continue.
- `next_cursor` is opaque and **bound to `version`**. If it no longer resolves
  (the collection changed mid-walk), the server returns the current manifest with
  a fresh `version`; firmware discards the partial walk and restarts at page one.
- `version` and `total_frames` describe the whole collection on every page;
  paging never changes `version`.

## Frame fetch

```
GET /api/v1/device/<device_id>/collection/frame/<digest>   (Bearer device token)
→ 200 raw bytes   ·   404 unknown/stale digest → re-sync the manifest
```

`application/octet-stream`, `ETag: "<digest>"`, `Cache-Control: immutable,
max-age=31536000`. Same content-addressed semantics as `/deck/frame/<digest>`; a
`404` always means the manifest is stale, re-fetch `/collection`.

## Version, sync, and orphans

- `version` = `sha256` (truncated to 16 hex) of what the device is syncing
  against: the collection id, each frame's id, position and `ttl_s`, the fit,
  the `producer` block, and each source file's size and modified time. It
  bumps on any change to frame membership, order, `ttl_s`, fit or the
  `producer` block, and when a file is replaced under the same name, so it is
  the single change signal. It does **not** include the frames' `digest`,
  `bytes`, `cache` or `url`: those are empty until the server has rendered a
  frame, and a version that moved as frames were rendered could never be
  synced against. A replaced file therefore moves the version through its
  size and modified time, and the manifest then carries its new `digest`
  under the same `frame_id`.
- Sync: compare the `/status` `collection.version` against your cached one; on
  mismatch `GET /collection`, then fetch only frames whose `digest` you don't
  already hold.
- Orphan cleanup is **client-side by contract**: delete cached files the current
  manifest no longer references. The server does not track device-side files.
- Forced resync: a content-derived version cannot signal an interrupted
  sync, a swapped card, or frames the device dropped. Settings → Devices has a
  **Resync** control that folds a per-device token into the version *after* the
  content digest. The manifest body is byte-identical; only the version moves.
  Firmware needs no extra support: it handles this as an ordinary content
  change. The device acts on it at its next wake.

## Producer extensions (opaque to the cache)

The `producer` object is keyed by `kind`. Firmware hands it to the matching
module; the shared cache ignores it.

### Album (`kind: "album"`)

```json
{ "album": { "playback": {
  "mode": "sequential | shuffle",
  "interval_s": 1800,
  "repeat": "loop | reshuffle | once"
} } }
```

- `interval_s` is a request; firmware **clamps** it to board/power bounds.
- Shuffle state is firmware-local. For the 32-frame slice a shuffle bag can be a
  bitset; it **resets when `version` changes** (new membership → new bag).
- `repeat`: `loop` replays in order, `reshuffle` draws a new bag, `once` holds
  the last frame.

Create albums through:

- Picture Gallery admin pages.
- MCP.
- The Companion API at `/api/app/v1/gallery/folders/{folder_id}/offline-album`, with the operator-granted `offline_albums:write` scope.

All three write the same records and follow the same rules: one enabled album per display, with explicit
permission to take over a display when saving. A display whose current report
explicitly lacks `frame_cache` is refused; one that hasn't checked in stays
bindable.

### Deck (`kind: "deck"`, future)

The Deck link graph (button/zone/swipe → target) moves into
`producer.deck.links` when Decks migrate to collections. Until then Decks stay on
the `deck_cache` path unchanged.

## Reporting and truthful state

Once playback is local the server is **not** the authority on the current frame,
and must not claim to be. The device reports (in the `/status` body and/or as
query params on `/frame` polls, mirroring `deck_page_id`):

```json
{ "collection": {
  "id": "album:kitchen",
  "version": "a1b2c3d4e5f60718",
  "cached": 32,
  "total": 127,
  "state": "playing | paused | syncing | error"
} }
```

An exact frame digest, if reported at all, is a **last-reported observation**,
not a live "current screen" contract. The Companion / Devices UI shows collection
id, version, cached/total, and state, not a guaranteed current image.

The shared heartbeat recorder reads the `/status` body on both transports.
The event log records state/version changes, excluding `cached`/`total` changes
during sync. The Devices card shows the report while that album remains bound
to the device.

A Companion API device-view field needs agreement through the contract-first
process before it ships.

## Interruption semantics

While a collection is playing:

- A **one-off Image or Dashboard push** to the display *interrupts* playback,
  shows the pushed frame, and playback **auto-resumes at the next interval**.
- Reassigning the display's content (binding a different rotation, deck, or
  album, or unbinding) *stops* the collection; the device drops playback state on
  the next `/status` (the `collection` envelope disappears or changes `id`).

## First slice (scope)

- Single active producer per device; the album producer on the new path, Decks
  still on `deck_cache`.
- Paged manifest (at most 64 frame entries per page), `max_frames = 32`;
  slice-1 firmware reads only the first page, which always holds every
  cache-eligible frame.
- Album playback: `sequential` / `shuffle`, clamped `interval_s`, `loop` /
  `reshuffle` / `once`.
- Authoring: a Gallery folder gains a "Use as offline album" action that renders
  the folder's images to panel frames (fit/fill, order) and emits this manifest.

Later, without a contract change: Decks as a `collection` producer, and
multiple concurrent producers per device.
