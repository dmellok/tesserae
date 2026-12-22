"""Local additions to the vendored Companion contract.

``contract/app-v1.openapi.yaml`` is a verbatim copy of
``charmmmz/tesserae-companion-ios`` ``Contracts/``. It stays verbatim: every
value Tesserae serves that the published contract hasn't caught up with
lives here instead, and ``_schema.py`` layers these over the spec at load.

Editing the vendored file directly is what this replaces. Doing that turned
re-vendoring from a copy into a merge (a plain overwrite would silently drop
our additions and fail a dozen tests with no clue why), and scattered the
deviations as comments only findable by whoever happened to read that region.

Each entry carries the version that started serving it and why it exists, so
"what are we ahead of the contract on" is one file rather than a grep.

**These are meant to disappear.** ``test_contract_errata.py`` asserts each
entry is still missing from the vendored file, so the first re-vendor that
includes one fails the suite and names the entry to delete. The list can't
quietly rot the way the inline comments did.

Two kinds of entry. :class:`Erratum` appends values to an enum, which is
most drift: a new feature flag, a new scope, a new error code.
:class:`SchemaErratum` adds whole keys to a mapping node, for the case an
enum can't express. Every object in the contract is
``additionalProperties: false``, so a response field we serve ahead of the
published contract isn't a lax validation, it's a hard failure, and the
schema has to gain the property before our own responses can be checked
against it at all.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class Erratum:
    """One value we serve that the vendored contract doesn't list yet.

    ``pointer`` is a slash-separated path into the spec, naming the enum the
    values belong to. ``since`` is the Tesserae version that started serving
    them; ``why`` is what to tell the contract's owner when upstreaming."""

    pointer: str
    values: tuple[str, ...]
    since: str
    why: str


@dataclass(frozen=True)
class SchemaErratum:
    """One or more keys we serve that a mapping node doesn't carry yet.

    ``pointer`` names the mapping (a schema's ``properties``, or
    ``components/schemas`` itself); ``patch`` holds the keys to add, each
    transcribed from the client's own contract rather than invented here,
    so a re-vendor replaces them with the identical published text."""

    pointer: str
    patch: dict[str, Any] = field(default_factory=dict)
    since: str = ""
    why: str = ""


_DASHBOARD_SETTINGS = yaml.safe_load(
    Path(__file__).with_name("dashboard_settings.openapi.yaml").read_text(encoding="utf-8")
)

ERRATA: tuple[Erratum, ...] = (
    Erratum(
        pointer="components/schemas/Capabilities/properties/features/items/enum",
        values=("device_display_mode",),
        since="vNext (unreleased)",
        why="Paired clients can select frames or a saved native panel per display.",
    ),
    Erratum(
        pointer="components/schemas/ErrorResponse/properties/error/properties/code/enum",
        values=("native_unavailable",),
        since="vNext (unreleased)",
        why="Enabling a native panel requires compatible firmware and a saved panel.",
    ),
    Erratum(
        pointer="components/schemas/Capabilities/properties/features/items/enum",
        values=("device_mode_observations", "device_status_observations"),
        since="vNext (unreleased)",
        why="Local-first upload of confirmed Bluetooth observations from any client, without changing delivery gates.",
    ),
    Erratum(
        pointer="components/schemas/Capabilities/properties/features/items/enum",
        values=("dashboard_settings", "dashboard_component_settings"),
        since="vNext (unreleased)",
        why="Native Dashboard editing; iOS contract 30b32d42dec5db2a318b9dccfba2fa214d7325a6.",
    ),
    Erratum(
        pointer="components/schemas/Capabilities/properties/features/items/enum",
        values=("dashboard_native_controls",),
        since="vNext (unreleased)",
        why="Header-negotiated native conditional fields, numeric sliders, location search and color editing.",
    ),
    Erratum(
        pointer="components/schemas/CompanionSessionAuthorization/properties/scopes/items/enum",
        values=("dashboards:write",),
        since="vNext (unreleased)",
        why="Optional Dashboard edit grant; never included in default pairing scopes.",
    ),
    Erratum(
        pointer="components/schemas/ErrorResponse/properties/error/properties/code/enum",
        values=("revision_conflict", "schema_conflict"),
        since="vNext (unreleased)",
        why="Concurrent page/schema edits require a fresh settings read before saving.",
    ),
    Erratum(
        pointer="components/schemas/Capabilities/properties/features/items/enum",
        values=("device_timeline",),
        since="v0.311.0",
        why=(
            "Per-display projection of the next visible updates, agreed in "
            "discussion #232. Advertised only where a scheduler is running, "
            "since the projection replays that engine's own gates."
        ),
    ),
    Erratum(
        pointer="components/schemas/Capabilities/properties/features/items/enum",
        values=("webpage_headers",),
        since="v0.313.0",
        why=(
            "POST /webpages accepts an optional headers object (#234), for a "
            "page behind a bearer token or API key. Advertised separately from "
            "webpage_push because a client sending headers to a server that "
            "predates it gets a 400 from additionalProperties: false."
        ),
    ),
)

_DEVICE_LOOKUP = yaml.safe_load(
    Path(__file__).with_name("device_lookup.openapi.yaml").read_text(encoding="utf-8")
)

_DISPLAY_MODE = yaml.safe_load(
    Path(__file__).with_name("display_mode.openapi.yaml").read_text(encoding="utf-8")
)

_DEVICE_MODE = yaml.safe_load(
    Path(__file__).with_name("device_mode.openapi.yaml").read_text(encoding="utf-8")
)

_NATIVE_PREVIEW = yaml.safe_load(
    Path(__file__).with_name("native_preview.openapi.yaml").read_text(encoding="utf-8")
)

SCHEMA_ERRATA: tuple[SchemaErratum, ...] = (
    SchemaErratum(
        pointer="paths",
        patch=_DISPLAY_MODE["paths"],
        since="vNext (unreleased)",
        why="Read or change how a paired display presents its content.",
    ),
    SchemaErratum(
        pointer="components/schemas",
        patch=_DISPLAY_MODE["schemas"],
        since="vNext (unreleased)",
        why="Expose the saved display mode and why native might be unavailable.",
    ),
    SchemaErratum(
        pointer="paths",
        patch=_NATIVE_PREVIEW["paths"],
        since="vNext (unreleased)",
        why="Let paired clients request a PNG of the active native panel by revision.",
    ),
    SchemaErratum(
        pointer="components/schemas/Device/properties",
        patch=_NATIVE_PREVIEW["device_fields"],
        since="vNext (unreleased)",
        why="Advertise a native panel preview independently of previously served frames.",
    ),
    SchemaErratum(
        pointer="paths",
        patch=_DEVICE_MODE["paths"],
        since="vNext (unreleased)",
        why="Confirmed Bluetooth mode upload based on the iOS contract, with platform-neutral sources.",
    ),
    SchemaErratum(
        pointer="components/schemas",
        patch=_DEVICE_MODE["schemas"],
        since="vNext (unreleased)",
        why="Mode observation request and advisory status with client-defined source identifiers.",
    ),
    SchemaErratum(
        pointer="components/schemas/Device/properties",
        patch=_DEVICE_MODE["device_properties"],
        since="vNext (unreleased)",
        why="Last confirmed mode, with its observation and receipt times.",
    ),
    SchemaErratum(
        pointer="paths",
        patch=_DASHBOARD_SETTINGS["paths"],
        since="vNext (unreleased)",
        why="Scoped settings and field choices endpoints from the pinned iOS contract.",
    ),
    SchemaErratum(
        pointer="components/schemas",
        patch=_DASHBOARD_SETTINGS["schemas"],
        since="vNext (unreleased)",
        why="Settings models from iOS 30b32d42dec5db2a318b9dccfba2fa214d7325a6.",
    ),
    SchemaErratum(
        pointer="components/schemas/ErrorResponse/properties/error/properties",
        patch=_DASHBOARD_SETTINGS["error_fields"],
        since="vNext (unreleased)",
        why="Safe field validation errors from the same pinned iOS contract; never echo secrets.",
    ),
    SchemaErratum(
        pointer="paths",
        patch=_DEVICE_LOOKUP["paths"],
        since="vNext (unreleased)",
        why="Resolve only a MAC the caller already knows, without enumerating hardware credentials.",
    ),
    SchemaErratum(
        pointer="components/schemas",
        patch=_DEVICE_LOOKUP["schemas"],
        since="vNext (unreleased)",
        why="Request and minimal ID-only response shared with the iOS known-MAC lookup contract.",
    ),
    SchemaErratum(
        pointer="components/schemas/Panel/properties",
        patch={
            "refresh_floor_s": {
                "description": (
                    "The repaint floor the panel's profile lists for its glass, in "
                    "seconds, or null when the profile lists none (most kinds). A "
                    "declaration, not a promise about when the next frame lands: "
                    "the server gates nothing on it. Use it to explain why a panel "
                    "that was just pushed to has not changed yet."
                ),
                "type": "integer",
                "minimum": 1,
                "nullable": True,
            },
        },
        since="v0.428.0",
        why=(
            "#250 reports the refresh_floor_s that 41 hardware profiles list, which "
            "the server previously read nowhere. Panel is additionalProperties: "
            "false, so the Companion API's own device responses cannot be validated "
            "against the published shape until it carries this."
        ),
    ),
    SchemaErratum(
        pointer="components/schemas/Limits/properties",
        patch={
            "device_timeline_max_hours": {
                "description": (
                    "Largest hours window GET /devices/{device_id}/upcoming "
                    "accepts. Required whenever device_timeline is advertised."
                ),
                "type": "integer",
                "minimum": 1,
            },
            "device_timeline_max_events": {
                "description": (
                    "Largest limit GET /devices/{device_id}/upcoming accepts. "
                    "Required whenever device_timeline is advertised."
                ),
                "type": "integer",
                "minimum": 1,
            },
        },
        since="v0.311.0",
        why="Query bounds for the #232 timeline, advertised rather than hard-coded.",
    ),
    SchemaErratum(
        pointer="components/schemas/WebpagePushRequest/properties",
        patch={
            "headers": {
                "description": (
                    "Optional request headers for a page behind header-based "
                    "authentication. Applied only to the target URL's own origin, "
                    "never to redirects elsewhere or to third-party subresources. "
                    "User-Agent is honoured as the browser identity for the "
                    "capture. Transport and browser-managed headers (Host, "
                    "Content-Length, Connection, Transfer-Encoding, Cookie, "
                    "Proxy-*, Sec-*) are rejected with invalid_request. Values are "
                    "never logged or recorded in History."
                ),
                "type": "object",
                "maxProperties": 20,
                "additionalProperties": {"type": "string", "maxLength": 4096},
            },
        },
        since="v0.313.0",
        why=(
            "The #234 request-headers field. WebpagePushRequest is "
            "additionalProperties: false, so our own responses can't be "
            "validated against the published shape until it carries this."
        ),
    ),
    SchemaErratum(
        pointer="components/schemas",
        patch={
            "DeviceUpcomingEvent": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "id",
                    "scheduled_at",
                    "cause",
                    "effect",
                    "certainty",
                    "lineup_id",
                    "lineup_name",
                    "dashboard_id",
                    "dashboard_name",
                ],
                "properties": {
                    "id": {"type": "string", "minLength": 1},
                    "scheduled_at": {"type": "string", "format": "date-time"},
                    "cause": {
                        "type": "string",
                        "enum": [
                            "daily",
                            "interval",
                            "cycle",
                            "home_return",
                            "dashboard_refresh",
                            "widget_refresh",
                        ],
                    },
                    "effect": {"type": "string", "enum": ["change_screen", "refresh_screen"]},
                    "certainty": {
                        "type": "string",
                        "enum": ["scheduled", "conditional", "estimated"],
                    },
                    "lineup_id": {"type": "string", "nullable": True},
                    "lineup_name": {"type": "string", "nullable": True},
                    "dashboard_id": {"type": "string", "nullable": True},
                    "dashboard_name": {"type": "string", "nullable": True},
                },
            },
            "DeviceUpcomingResponse": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "device_id",
                    "generated_at",
                    "timezone",
                    "through_at",
                    "current_frame_at",
                    "events",
                ],
                "properties": {
                    "device_id": {"type": "string", "minLength": 1},
                    "generated_at": {"type": "string", "format": "date-time"},
                    "timezone": {"type": "string", "minLength": 1},
                    "through_at": {"type": "string", "format": "date-time"},
                    "current_frame_at": {
                        "type": "string",
                        "format": "date-time",
                        "nullable": True,
                    },
                    "events": {
                        "type": "array",
                        "items": {"$ref": "#/components/schemas/DeviceUpcomingEvent"},
                    },
                },
            },
        },
        since="v0.311.0",
        why=(
            "Response shapes for GET /devices/{device_id}/upcoming, transcribed "
            "from the proposal in discussion #232 so our own responses can be "
            "validated before the client publishes the endpoint."
        ),
    ),
)


def _resolve(spec: dict[str, Any], pointer: str) -> Any:
    node: Any = spec
    for part in pointer.split("/"):
        node = node[part]
    return node


def missing_values(spec: dict[str, Any], erratum: Erratum) -> tuple[str, ...]:
    """The erratum's values the vendored spec doesn't already carry.

    Empty means the contract caught up and the entry should be deleted."""
    present = set(_resolve(spec, erratum.pointer))
    return tuple(v for v in erratum.values if v not in present)


def missing_keys(spec: dict[str, Any], erratum: SchemaErratum) -> tuple[str, ...]:
    """The schema erratum's keys the vendored spec doesn't already carry."""
    try:
        present = _resolve(spec, erratum.pointer)
    except KeyError:
        return tuple(erratum.patch)
    return tuple(k for k in erratum.patch if k not in present)


def apply(spec: dict[str, Any]) -> dict[str, Any]:
    """Layer every erratum onto a freshly-loaded spec, in place.

    Adds rather than replaces, and skips anything the spec already carries,
    so applying to a re-vendored file that caught up is a no-op instead of a
    duplicate or an overwrite of the published shape."""
    for erratum in ERRATA:
        target = _resolve(spec, erratum.pointer)
        for value in missing_values(spec, erratum):
            target.append(value)
    for schema_erratum in SCHEMA_ERRATA:
        node = _resolve(spec, schema_erratum.pointer)
        for key in missing_keys(spec, schema_erratum):
            node[key] = schema_erratum.patch[key]
    return spec
