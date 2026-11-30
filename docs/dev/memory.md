# Server memory

Photo rendering allocates native Pillow buffers outside Python's tracked heap.
On glibc, freed buffers can stay in separate allocator arenas for each worker
thread. A rising RSS with stable image and browser-context counts can therefore
come from allocator retention. Python garbage collection alone cannot reclaim
those free native pages.

The Docker image sets `MALLOC_ARENA_MAX=2` to limit these arenas. For a Linux
installation outside Docker, set that variable before starting Python:

```sh
MALLOC_ARENA_MAX=2 tesserae
```

Gallery reads orientation and dimensions from metadata. JPEG thumbnails and
cell-sized copies ask the decoder to shrink before loading pixels. Other image
formats use their normal decoder. Preview work is limited to 64 pending tasks,
failed-preview backoff to 64 keys, and Gallery listings to 32 folders.

## Container budget

The example Compose file limits the whole container, including Chromium, to
2 GiB of RAM with no additional swap. Adjust both `mem_limit` and
`memswap_limit` for the host's budget and the largest photos it must render.
A container limit contains future growth; allocator settings alone do not.

Home Assistant's app configuration has no `memory` or `mem_limit` key. Such
unknown keys are ignored. For a local add-on, apply the limit to its running
container after the Supervisor creates it:

```sh
docker update --memory 2g --memory-swap 2g <container-name>
docker inspect --format '{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}' <container-name>
```

Both values must be `2147483648`. Only `docker restart` keeps the limit. The
Supervisor removes and recreates the container whenever it starts the app: on
an app restart, update or rebuild, a watchdog restart and a host reboot. Each
of those drops the limit, so reapply and verify it after every one. The Compose
settings do not apply to HA apps.

References: [glibc allocator tunables](https://sourceware.org/glibc/manual/latest/html_node/Memory-Allocation-Tunables.html),
[HA app configuration](https://contributors.home-assistant.io/apps/reference/configuration/).
