# Tesserae, official Docker image.
#
# Base: Microsoft's Playwright Python image. It ships Chromium plus
# every X / fontconfig / NSS library Playwright's headless browser
# needs, pre-installed and at the right version for the bundled
# Playwright Python package. Installing that on a vanilla python:slim
# image is a 200-line apt-get litany that breaks every time Debian
# renames a package, the Playwright image is maintained by the
# people who own the version coupling, so it's the right base for a
# renderer that launches a browser to compose dashboards.
#
# Size: ~970 MB compressed to pull, ~2.5 GB on disk uncompressed.
# Most of that is Chromium and its sandboxes, worth it for a self-
# hosted appliance that needs to render real web pages.

# Pin the Playwright minor that matches our pyproject constraint
# (playwright>=1.65,<1.66). Bumping the image tag and the constraint
# together keeps Chromium and the Playwright Python client in lockstep,
# the bundled chromium revision (e.g. ``chromium_headless_shell-1255``
# for 1.65) is what the matching Python wheel goes looking for at
# launch. A mismatch boots the container fine but errors at first
# render with "Executable doesn't exist at /ms-playwright/...".

# Generate the Docker dependency manifest from the project's source of truth.
# Run this tiny stage on the build platform so multi-architecture builds do not
# invoke Python under QEMU. BuildKit keys the following cross-stage COPY by the
# generated file content, so a version-only pyproject change still reuses the
# expensive dependency layer.
FROM --platform=$BUILDPLATFORM mcr.microsoft.com/playwright/python:v1.65.3-noble AS dependency-manifest
COPY pyproject.toml /tmp/pyproject.toml
RUN python -c "import pathlib, tomllib; project = tomllib.loads(pathlib.Path('/tmp/pyproject.toml').read_text()); pathlib.Path('/tmp/requirements.txt').write_text('\n'.join(project['project']['dependencies']) + '\n')"

FROM ubuntu:24.04 AS chroma-search
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev
COPY app/chroma/search.c /tmp/search.c
RUN cc -O3 -shared -fPIC -o /tmp/search.so /tmp/search.c -lm

FROM mcr.microsoft.com/playwright/python:v1.65.3-noble

# Where Playwright looks for installed browsers. The base image puts
# Chromium here; setting it explicitly so any later `playwright install`
# call lands in the same spot rather than user-home (which we drop).
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

# Waitress's image requests run on many long-lived threads. glibc otherwise
# gives them separate arenas that retain large freed Pillow pixel buffers.
# Bound those arenas; operators can override this with a container env var.
ENV MALLOC_ARENA_MAX=2

# Flag the runtime so Settings → System hides the in-app self-update
# card and shows a `docker pull` hint instead. The updater would
# refuse here regardless (git pull inside a layered filesystem would
# lose the next image rebuild), this just stops us advertising a
# button that doesn't apply.
ENV TESSERAE_IN_DOCKER=1
# Release channel the image was built from; docker.yml passes ``edge`` for
# main-branch pushes and ``stable`` for tag builds. The heartbeat reports it.
ARG TESSERAE_CHANNEL=stable
ENV TESSERAE_CHANNEL=${TESSERAE_CHANNEL}

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# ``gosu`` is what the entrypoint uses to drop privileges after fixing
# the bind-mount ownership. It's a single ~2 MB static binary; the
# obvious alternative ``su-exec`` only ships on Alpine. The base
# image's ``setpriv`` works too but lacks gosu's standard semantics.
#
# ``fonts-noto-color-emoji`` is the de-facto Linux colour-emoji font.
# Widgets that paint country flags (f1_next, sky_*) and any other
# Unicode emoji need this to render properly inside the headless
# Chromium that drives the composer, without it, flag emojis fall
# back to regional-indicator letter pairs in boxes. ~12 MB on top
# of the existing image, paid once for every emoji widget.
#
# Keep this stable system layer ahead of dependency and source copies:
# an app-only release should not make operators pull it again.
RUN apt-get update \
    && apt-get install -y --no-install-recommends gosu fonts-noto-color-emoji \
    && rm -rf /var/lib/apt/lists/* \
    && gosu nobody true

# Install runtime dependencies before copying pyproject.toml or source. The
# generated manifest keeps this expensive layer reusable when only the app or
# its version changes.
COPY --from=dependency-manifest /tmp/requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt

# numpy 2.4 raised its x86-64 wheel baseline to x86-64-v2 (SSE4.2, POPCNT), so
# on a pre-2009 CPU, or in a VM given a basic CPU model such as Proxmox's
# default kvm64, the image could not start: numpy failed to import (#361). The
# Home Assistant App cannot be rebuilt by its users, so the image pins the last
# line whose wheels run there. Pass --build-arg NUMPY_SPEC= (empty) to keep the
# newest numpy on hardware known to be x86-64-v2 or arm64.
ARG NUMPY_SPEC="numpy<2.4"
RUN if [ -n "$NUMPY_SPEC" ]; then pip install "$NUMPY_SPEC"; fi

# Copy the whole source tree after the stable layers. Tesserae's loaders
# resolve plugins/, renderers/, devices/, hardware/, templates/, and
# static/ from REPO_ROOT, so the install needs to leave the source tree
# in place rather than just copying app/ into site-packages.
COPY pyproject.toml /app/
COPY app/        /app/app/
COPY packages/tesserae-mcp/tesserae_mcp/ /app/packages/tesserae-mcp/tesserae_mcp/
COPY --from=chroma-search /tmp/search.so /app/app/chroma/search.so
COPY plugins/    /app/plugins/
COPY renderers/  /app/renderers/
COPY devices/    /app/devices/
COPY hardware/   /app/hardware/
COPY schema/     /app/schema/
# OTA trusted public keys (ota/keys/<key_id>.pub). load_trusted_keys()'s
# default dir is <repo>/ota/keys, so without this the image ships no trust
# anchor and OTA descriptor verification / staging finds an empty key set.
COPY ota/        /app/ota/
COPY templates/  /app/templates/
COPY static/     /app/static/

# Editable install: ``pip install -e .`` is what install.sh + install.ps1
# do for the same reason, pyproject.toml's
# ``tool.setuptools.packages.find`` excludes data/ plugins/ renderers/
# devices/, so a regular install would land app/ in site-packages and
# REPO_ROOT (resolved from app_factory.__file__) would point at
# site-packages where none of those folders live. Editable keeps
# REPO_ROOT = /app so the loaders find their content.
RUN pip install -e /app --no-deps

# Refresh the CA bundle and the time zone data. The pinned Playwright tag
# is never rebuilt, so both are frozen at the tag's build date.
# ``ca-certificates`` then misses root distrusts, e.g. emSign ECC Root
# CA - G3 and Comodo AAA Services after the October 2026 eMudhra key
# compromise; Tesserae's outbound HTTPS goes through urllib, which
# trusts this bundle. ``tzdata`` then misses zone changes, e.g.
# America/Edmonton in tzdb 2026c (#705); Python's zoneinfo reads these
# files before the tzdata wheel, so the scheduler, quiet hours and the
# server's clocks follow them. (The renderer's Chromium carries its own
# zone data, which only a newer Playwright tag brings.) This sits after
# the source copy on purpose: the build cache reuses every layer above
# it, so placed there it would refresh once and then go stale again.
# Here it reruns on every build as one small extra layer to pull.
RUN apt-get update \
    && apt-get install -y --no-install-recommends --only-upgrade ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/*

# Persistent state, settings.json, pages, schedules, events DB, render
# cache, gallery photos, backups. Tesserae's default data_root is
# REPO_ROOT/data, which inside the image is /app/data. Mounting a
# host path or named volume here is all docker-compose has to do.
VOLUME ["/app/data"]

# Entrypoint script starts as root, chowns /app/data to pwuser (uid
# 1001) so a host-side bind mount with the wrong UID still works, then
# re-execs the command under ``gosu pwuser`` so the actual Tesserae
# process runs unprivileged. Without this, ``docker compose up`` on a
# fresh host creates ./data as the host user (typically uid 1000) and
# Tesserae's first ``mkdir(data/plugins)`` EPERMs. Defence in depth,
# not a widget sandbox, widgets execute in the same Python process
# and can read anything pwuser can read (tracked separately as issue
# #3). This just stops a container escape from landing in root.
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh && \
    mkdir -p /app/data && \
    chown -R pwuser:pwuser /app

# NOTE: no ``USER pwuser`` here. The entrypoint runs as root just long
# enough to fix /app/data ownership, then drops to pwuser via gosu
# before exec'ing the CMD.

# HTTP admin / renders endpoint. The embedded MQTT broker (if the
# user enables it via Settings → Server → MQTT) listens on 1883 -
# that port only matters if the operator publishes it from compose.
# Documentation only: EXPOSE does not publish ports. Custom Visionect ports
# need matching bridge mappings (or host networking); see the quickstart.
EXPOSE 8765 11113

# The commit the image was built from; docker.yml passes ``github.sha``. An
# edge install compares it to the head of main for its topbar update badge
# (app/version_check). Declared last on purpose: it changes on every push, and
# anywhere earlier it would invalidate every cached layer below it.
ARG TESSERAE_BUILD_SHA=""
ENV TESSERAE_BUILD_SHA=${TESSERAE_BUILD_SHA}

ENTRYPOINT ["docker-entrypoint.sh"]
# `tesserae` is the console script declared in pyproject [project.scripts].
# Defaults to waitress on 0.0.0.0:8765. No explicit --port here: an
# explicit flag would override the TESSERAE_BIND_PORT env var, which is
# how compose users move the web port off 8765 without overriding this
# CMD (the port default resolves env-then-8765 in app/main.py).
CMD ["tesserae"]
