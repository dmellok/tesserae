"""File-backed store for saved dashboards.

A page is a Pydantic model, a panel grid plus N positioned cells, each cell
naming a plugin and carrying its options. The store is a JSON file at
``data/core/pages.json`` keyed by page id.

mypy --strict applies to this module, see pyproject.toml.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from app.state.panel_store import CanvasLayout, CanvasStore
from app.state.tile_rules import ShowWhen, TileContent, lenient_otherwise, lenient_show_when
from app.state.widget_update_schedule import WidgetUpdateSchedule

logger = logging.getLogger(__name__)


class Panel(BaseModel):
    """Panel dimensions in composition orientation (the panel's mounted form).

    ``w``/``h`` are the canvas the composer renders at, already in the
    chosen aspect (portrait = tall). Each renderer maps that canvas onto
    its client's fixed native buffer. ``flip`` adds a 180° turn for an
    upside-down physical mount, the only mount detail the renderer can't
    infer from aspect alone.

    ``gamut`` is the physical panel's colour gamut; the .bin packer keys
    its palette + nibble LUT off it (``waveshare_e6`` default, or
    ``inky_7colour`` for the 7-colour ACeP Inky Impression). Irrelevant to
    the PNG path (the on-device inky library projects its own gamut).

    ``underscan`` insets the rendered frame by N pixels on every edge so
    content clears a physical mat / bezel covering the screen edge. The
    border sits under the mat. Applied per-device in the renderers."""

    w: int = Field(..., gt=0)
    h: int = Field(..., gt=0)
    flip: bool = False
    # v0.69.16: some panels (PicPak 4-colour BWRY, notably) scan their
    # rows bottom-to-top at the hardware level. The firmware streams
    # bytes straight to SPI, so the renderer has to flip rows vertically
    # before packing or the image lands upside down. Distinct from
    # ``flip`` (a full 180° rotation for upside-down mounts): ``vflip``
    # only reverses rows, columns stay put. Set via the device manifest;
    # ``False`` for every panel Tesserae shipped support for pre-v0.69.16.
    vflip: bool = False
    gamut: str = "waveshare_e6"
    underscan: int = Field(default=0, ge=0)
    # Firmware-native row stride. The panel hardware fixes its (w, h)
    # regardless of how the user has the composition oriented, the
    # renderer must pack at these dims (firmware streams straight to
    # SPI / the device's display buffer). Optional: populated from
    # PANEL_PRESETS or a device manifest's ``native_w``/``native_h``
    # block at resolution time. Renderers fall back to (w, h) when
    # absent, matching pre-v0.19.19 behaviour for custom / unknown
    # panels. Not persisted on pages, pages serialize their own
    # ``panel`` optional override but native dims are a hardware fact,
    # not a per-page choice.
    native_w: int | None = Field(default=None, gt=0)
    native_h: int | None = Field(default=None, gt=0)
    # Hidden-column padding inside the native buffer. Small panels often
    # have a controller stride wider than the glass (Seeed 2.13" BWRY:
    # 122 visible columns in a 128-column JD79676 buffer, 6 hidden). When
    # set (0 is meaningful: hidden columns after the visible area), the
    # .bin packers paste the composition into a white native-size canvas
    # at this x-offset instead of scaling it to the native width. None
    # keeps the legacy scale-to-native behaviour for manifests that
    # declare native dims as a pure orientation fact.
    col_offset: int | None = Field(default=None, ge=0)
    # True when the native dims came from the device itself (a manifest
    # block, or a client declaring ``rotation`` at registration) rather
    # than from the dims-matching preset fallback in ``device_panel``.
    # The .bin renderers pack at native dims either way, but a renderer
    # whose output shape used to follow the composition (the
    # CircuitPython pair) can only start rotating onto the buffer when
    # the device actually vouched for it; a guess from the preset table
    # would silently reshape frames for panels already painting
    # correctly (issue #200).
    native_declared: bool = False

    @property
    def declared_native(self) -> tuple[int, int] | None:
        """The client's framebuffer dims, but only when the device vouched
        for them (a manifest block, a ``rotation`` sent at registration,
        or the size a TRMNL client reports on its polls). ``None`` when
        the dims were guessed from the preset table, so a renderer whose
        output shape follows the composition doesn't start turning
        frames for a panel that was already painting correctly."""
        if self.native_declared and self.native_w is not None and self.native_h is not None:
            return (self.native_w, self.native_h)
        return None


class Cell(BaseModel):
    """One positioned widget. Coordinates are in panel pixels.

    ``plugin`` is optional so the editor can apply a layout template
    (which creates positioned-but-unassigned cells) before the user
    picks which widget renders into each slot. The composer skips
    cells where ``plugin`` is None / empty rather than 500-ing.

    ``theme`` is an optional per-cell override of the page-level theme.
    When set, the composer emits ``data-theme="<id>"`` on the cell
    element so the Spectra semantic tokens (--bg / --surface / accents)
    rebind for just that subtree. ``None`` (the default) inherits from
    the page.

    ``style`` is the equivalent per-cell override for the typographic
    style axis (``data-style``). Themes and styles are orthogonal: a
    cell may override one without touching the other.
    """

    id: str
    plugin: str | None = None
    x: int = Field(..., ge=0)
    y: int = Field(..., ge=0)
    w: int = Field(..., gt=0)
    h: int = Field(..., gt=0)
    theme: str | None = None
    style: str | None = None
    font: str | None = None
    options: dict[str, Any] = Field(default_factory=dict)
    # Per-placement opt-in for manifest-declared ``updates.on_change`` events.
    # False preserves every existing dashboard's pull/schedule-only behaviour;
    # the event coordinator (a later stage) will also require the current
    # plugin manifest to declare a matching source before acting on this bit.
    update_on_change: bool = False
    # Optional host-owned daily refresh for time-dependent widget output.
    # None is the compatibility default. The current plugin manifest must
    # declare the matching ``updates.on_schedule`` kind before it can run.
    update_schedule: WidgetUpdateSchedule | None = None
    # Per-cell content zoom. Inverse-sized at render time: the widget
    # paints into a 1/zoom virtual container that's transform-scaled back
    # up to the cell box, so text/icons grow without breaking layout. The
    # slider in the editor exposes 0.25–2.0; the wider 0.25–3.0 envelope is
    # the explicit-JSON safety net.
    zoom: float = Field(default=1.0, ge=0.25, le=3.0)
    # v0.71.x per-cell padding override (r/eink launch feedback). None
    # means "inherit the page-level gap"; an integer means "use this
    # value on all four inner edges", ignoring the gap and the
    # ``render.full_bleed`` manifest flag. Clamped to the same 0..80
    # envelope the page-level corner-radius slider uses so the UI
    # doesn't need a second range.
    padding_override: int | None = Field(default=None, ge=0, le=80)
    # v0.74.x per-cell dither override (issue #86). None means "inherit
    # the widget's ``render.dither`` manifest hint" (the default, so
    # existing pages are unchanged). ``"none"`` forces this cell onto the
    # flat nearest-colour path; ``"auto"`` forces the frame's dither even
    # when the widget's manifest opted out. Consumed by
    # ``app.dither_regions.regions_from_page``.
    dither: str | None = None
    # Touch actions (issue #49). ``on_tap`` overrides the widget
    # manifest's ``on_tap`` default for this cell; the string form is
    # the ``button_actions`` grammar (``refresh`` / ``page:<id>`` /
    # ``webhook:<url>`` / …), the dict form is reserved for structured
    # actions. ``on_swipe`` maps directions (up/down/left/right) to
    # action specs. None inherits the widget default (tap) / declares no
    # swipe actions. The composer stamps these as ``data-on-tap`` /
    # ``data-on-swipe`` on the cell container; the render-time extractor
    # turns them into the frame's touch region map.
    on_tap: str | dict[str, Any] | None = None
    on_swipe: dict[str, str | dict[str, Any]] | None = None
    # Slider gesture (phase 3): ``{"axis": "x"|"y", "action": <spec>}``;
    # the whole cell becomes a slider, ``{value}`` in the action receives
    # the stroke's 0-100 position along the axis.
    on_slide: dict[str, Any] | None = None
    # "Show when" rules (app.state.tile_rules). None, the default, is
    # "always shown", so every page saved before this keeps its behaviour.
    # ``otherwise`` is what the tile shows while the rules don't hold; None
    # leaves the box blank in the page background. Read leniently: a rule
    # this version can't read is dropped rather than failing the page store.
    show_when: ShowWhen | None = None
    otherwise: TileContent | None = None

    @field_validator("show_when", mode="before")
    @classmethod
    def _read_show_when(cls, value: Any) -> Any:
        return lenient_show_when(value)

    @field_validator("otherwise", mode="before")
    @classmethod
    def _read_otherwise(cls, value: Any) -> Any:
        return lenient_otherwise(value)

    @model_validator(mode="after")
    def _canonicalize_touch(self) -> Cell:
        """Canonicalise touch actions on write/load so the editor decodes
        them and dispatch sees the same shape (issue #49). See the mirror
        on ``panel_store.Element``."""
        from app.touch_regions import canonical_action, canonical_slide, canonical_swipe

        object.__setattr__(self, "on_tap", canonical_action(self.on_tap))
        object.__setattr__(self, "on_swipe", canonical_swipe(self.on_swipe))
        object.__setattr__(self, "on_slide", canonical_slide(self.on_slide))
        return self


CUSTOM_CSS_MAX_CHARS = 20_000
_STYLE_CLOSE_RE = re.compile(r"<\s*/\s*style", re.IGNORECASE)


def clean_custom_css(value: Any) -> str:
    """The stored form of a dashboard's custom CSS.

    The text is printed verbatim into a ``<style>`` element, so the one
    thing it must not contain is a closing style tag; ``</style`` becomes
    ``<\\/style`` (invalid CSS, inert HTML). Anything that is not a string
    stores as empty, and the length is capped so a pasted stylesheet can't
    bloat pages.json."""
    if not isinstance(value, str):
        return ""
    text = _STYLE_CLOSE_RE.sub("<\\/style", value)
    return text[:CUSTOM_CSS_MAX_CHARS]


class Page(BaseModel):
    """A saved dashboard.

    Bound devices supply the rendering dimensions (multi-head). Without
    one, explicit test-display dimensions override the legacy ``panel``
    size, or the virtual panel in app settings when no override is stored.

    ``device_ids`` ties the page to one or more devices. When non-empty:

    * the editor sizes the layout against those devices' panels, one
      preview per distinct aspect ratio
    * the push pipeline renders once per distinct panel and fans out
      each frame only to that panel's devices' renderers

    Empty means "no specific home", the page uses that fallback panel
    and fans out to every loaded renderer (legacy single-head).
    """

    id: str
    name: str
    # How this dashboard is authored + rendered. "grid" uses ``cells`` (the
    # preset/layout editor); "canvas" uses ``canvas`` (the freeform composer,
    # issue #60). Everything else (scheduling, rotation, binding, history) is
    # shared, so a canvas is a first-class dashboard.
    layout_kind: str = "grid"
    canvas: CanvasLayout | None = None
    panel: Panel | None = None
    # Per-dashboard test display. Unset dimensions inherit the virtual panel;
    # bounds match the existing dashboard design-size picker.
    test_display_w: int | None = Field(default=None, ge=100, le=4000)
    test_display_h: int | None = Field(default=None, ge=100, le=4000)
    test_display_gamut: str | None = None

    device_ids: list[str] = Field(default_factory=list)
    # Content-update cadence ("Updates" in the UI): how often this
    # page's content is worth re-rendering, in minutes. 0 (default) =
    # only when pushed (the original behaviour). Delivery is handled by
    # the scheduler's page-refresh pass, which re-renders on cadence and
    # sends ONLY to devices currently showing the page, so freshness is
    # a property of the page rather than a side effect of rotation
    # dwell (discussion #140).
    refresh_minutes: int = Field(default=0, ge=0, le=1440)
    # RETIRED (#629), kept only so stored data survives. From #144 a dashboard
    # could say how often a display showing it should wake, in seconds, and
    # that replaced the display's own interval. The interval is the display's
    # alone now: nothing reads this to decide a wake and no form, API or
    # import sets it. It stays on the model because a field the model does
    # not know is dropped on the next save, and the value has to remain
    # readable: ``app.wake_interval_migration`` carries it onto the displays
    # once, and keeping it is what lets that be undone (or an older version
    # be run against the same data).
    sleep_interval_s: int | None = Field(default=None, ge=1, le=604800)
    cells: list[Cell] = Field(default_factory=list)
    font: str | None = None
    # Spectra theme id, picks one of the self-contained semantic blocks
    # defined in static/style/spectra-tokens.css (light, dark, high-contrast,
    # sepia, nord, cool-gray, bauhaus, destijl, brutalist). Renders as
    # ``data-theme=<id>`` on the composer body; unknown ids fall back to
    # the :root defaults (light).
    theme: str = "light"
    # Spectra style id, the orthogonal typography/density/shape axis defined
    # in static/style/spectra-styles.css (standard, display, editorial, mono,
    # elegant, condensed, bauhaus, destijl, brutalist). Renders as
    # ``data-style=<id>`` on the composer body; unknown ids fall back to
    # ``standard``. The style controls font + scale + edges; the theme controls
    # colour, any pair composes.
    style: str = "standard"
    gap: int = 0
    corner_radius: int = 0
    # Free-form CSS for this dashboard (#366). Emitted once on the compose
    # page and once more inside every widget's shadow root, since a widget's
    # own markup is unreachable from page-level CSS. Cleaned on the way in
    # by ``clean_custom_css``: a ``</style`` is neutralised so the text can
    # never close the tag it is printed into, and the length is capped.
    custom_css: str = ""
    # Default matting is white. Older pages stored before this default
    # change have an empty string; the composer treats both as the
    # bleed (empty falls back to var(--bg) for theme-following, the
    # explicit default lays down white on new pages so the editor's
    # colour picker shows a sensible starting value rather than the
    # macro fallback of black).
    bleed_color: str = "#ffffff"
    icon: str | None = None
    # v0.71.0: page-level status bar. When enabled, an auto-managed
    # status_bar cell sits at (0, 0, panel.w, <the bar's height>) at
    # the top of the layout; other cells are shifted / rescaled to
    # fit into the remaining vertical space. #639: with the bar's
    # Orientation set to vertical it is a column down the left or right
    # edge at full height instead, and with its overlay option the
    # composer draws it over the other cells (the stored cells still
    # sit side by side; app.panel.fit_cells_to_panel reads the edge
    # from the bar cell's shape). ``status_bar_cell_id``
    # points to the auto-managed cell so we can find + rescale + remove
    # it on toggle-off without confusing it with a user-added
    # tesserae_status widget placed elsewhere.
    status_bar_enabled: bool = False
    status_bar_cell_id: str | None = None
    # Provenance marker. ``None`` for pages made in the UI; ``"mcp"`` for pages
    # an agent created over the MCP API, so the dashboards list can flag them.
    # ``exclude_none`` on dump keeps it absent for every existing page.
    created_by: str | None = None
    # Last-write metadata for the MCP concurrency guard (issue: agents and the
    # UI editing the same page between calls). ``updated_at`` is an ISO-8601 UTC
    # stamp; ``updated_by`` is the actor ("mcp" | "ui"). Both None on pages
    # written before this shipped; exclude_none keeps them absent.
    updated_at: str | None = None
    updated_by: str | None = None
    # Parked, not deleted. An archived dashboard keeps everything (cells,
    # bindings, history) but leaves the working list for the Archived tab,
    # drops out of the page pickers, and skips the background refresh
    # passes. Only a dashboard that no lineup references can be archived,
    # so a lineup never has to resolve a member that is out of service.
    archived: bool = False

    @model_validator(mode="before")
    @classmethod
    def _migrate_device_id(cls, data: Any) -> Any:
        """Back-compat: a pre-multi-head page stored a single ``device_id``.
        Fold it into ``device_ids`` on load so old pages.json keeps working."""
        if isinstance(data, dict) and "device_ids" not in data:
            legacy = data.get("device_id")
            data = {**data, "device_ids": [legacy] if legacy else []}
            data.pop("device_id", None)
        return data

    @field_validator("test_display_gamut")
    @classmethod
    def validate_test_display_gamut(cls, value: str | None) -> str | None:
        from app.quantizer import ACCEPTED_GAMUTS, canonicalise_gamut

        if value is None:
            return None
        if value not in ACCEPTED_GAMUTS:
            raise ValueError("Unknown test display type")
        return canonicalise_gamut(value)

    @field_validator("device_ids", mode="before")
    @classmethod
    def _dedupe_device_ids(cls, value: Any) -> Any:
        """Collapse repeats, keeping first-seen order.

        A binding is a set of devices, but it's stored as a list and not
        every write path checked. A repeated id used to double-list the
        dashboard under that device, inflate its "Push to N linked
        devices" count, and push to the same panel twice (#229). Fixing
        it here means existing pages.json heals on load, rather than
        needing every reader to defend itself."""
        if isinstance(value, list):
            return list(dict.fromkeys(v for v in value if isinstance(v, str) and v))
        return value

    @field_validator("custom_css", mode="before")
    @classmethod
    def _clean_custom_css(cls, value: Any) -> Any:
        return clean_custom_css(value)

    @field_validator("icon", mode="before")
    @classmethod
    def _strip_icon_prefix(cls, value: Any) -> Any:
        """Store Phosphor icon names bare (e.g. ``house``). Templates add
        the ``ph ph-`` class prefix themselves, so a stored ``ph-house``
        would render as ``ph-ph-house`` (no icon). Normalise on the way
        in, fixes legacy data on load and any future prefixed input."""
        if isinstance(value, str):
            cleaned = value.strip().removeprefix("ph-")
            return cleaned or None
        return value


def page_revision(page: Page) -> str:
    """Opaque revision of the whole saved page, including web/MCP-only fields."""
    encoded = json.dumps(page.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


class PageRevisionConflict(Exception):
    """The page changed after the caller read it."""


class PageStore:
    """Thread-safe, file-backed dictionary of pages.

    The file is rewritten whole on every save, pages are small (a handful of
    KB at most) and human-editable. No journaling; the OS-atomic rename keeps
    the file consistent if the process dies mid-write.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._pages: dict[str, Page] = {}
        # Listeners fire after every save / delete. HA discovery uses
        # this to refresh its per-page button entities. Exceptions are
        # logged and swallowed.
        self._listener_lock = threading.Lock()
        self._listeners: list[Callable[[], None]] = []
        # Delete listeners receive the deleted page id. Per-dashboard asset
        # cleanup hangs off this so every delete path (UI, MCP, bulk) frees
        # the page's folder without each caller having to remember to.
        self._delete_listeners: list[Callable[[str], None]] = []
        self._load()

    def add_listener(self, callback: Callable[[], None]) -> None:
        with self._listener_lock:
            if callback not in self._listeners:
                self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[], None]) -> None:
        with self._listener_lock, contextlib.suppress(ValueError):
            self._listeners.remove(callback)

    def add_delete_listener(self, callback: Callable[[str], None]) -> None:
        with self._listener_lock:
            if callback not in self._delete_listeners:
                self._delete_listeners.append(callback)

    def _notify_delete(self, page_id: str) -> None:
        with self._listener_lock:
            listeners = list(self._delete_listeners)
        for cb in listeners:
            try:
                cb(page_id)
            except Exception:
                logger.exception("PageStore delete listener %r raised", cb)

    def _notify(self) -> None:
        with self._listener_lock:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb()
            except Exception:
                logger.exception("PageStore listener %r raised", cb)

    def _load(self) -> None:
        if not self._path.exists():
            return
        raw = json.loads(self._path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"{self._path} must contain a JSON object keyed by page id")
        self._pages = {pid: Page.model_validate(p) for pid, p in raw.items()}

    def _flush(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(self._path.suffix + ".tmp")
        payload = {
            pid: page.model_dump(mode="json", exclude_none=True)
            for pid, page in self._pages.items()
        }
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(self._path)

    def get(self, page_id: str) -> Page | None:
        with self._lock:
            return self._pages.get(page_id)

    def list_active(self) -> list[Page]:
        """Every page that is not archived: what the pickers, the lineup
        library, and the refresh passes see. ``list()`` stays the full set
        for anything that resolves an id it already holds (history names,
        lineup members, cleanup). Defined above ``list`` so the annotation
        still names the builtin, not the method."""
        with self._lock:
            return [p for p in self._pages.values() if not p.archived]

    def list(self) -> list[Page]:
        with self._lock:
            return list(self._pages.values())

    def save(self, page: Page) -> None:
        with self._lock:
            self._pages[page.id] = page.model_copy(deep=True)
            self._flush()
        self._notify()

    def update_if_revision(
        self, page_id: str, revision: str, transform: Callable[[Page], Page]
    ) -> Page | None:
        """Compare and patch under the same lock used by every save/delete.

        The transform gets a detached copy; a rejected edit cannot mutate the
        saved page. Listeners run outside the lock, as for ordinary saves.
        """
        with self._lock:
            current = self._pages.get(page_id)
            if current is None:
                return None
            if page_revision(current) != revision:
                raise PageRevisionConflict
            updated = transform(current.model_copy(deep=True))
            if updated.id != page_id:
                raise ValueError("A page update cannot change its id")
            self._pages[page_id] = updated
            try:
                self._flush()
            except Exception:
                self._pages[page_id] = current
                raise
        self._notify()
        return updated.model_copy(deep=True)

    def delete(self, page_id: str) -> bool:
        with self._lock:
            existed = page_id in self._pages
            self._pages.pop(page_id, None)
            if existed:
                self._flush()
        if existed:
            self._notify()
            self._notify_delete(page_id)
        return existed


def migrate_canvases_to_pages(canvas_store: CanvasStore, page_store: PageStore) -> int:
    """Copy legacy standalone canvas documents into the ``PageStore`` as canvas
    pages (issue #60), unless a page with that id already exists. Non-destructive:
    the old canvases file is left in place. Returns the number migrated.

    Lets an install with existing composer canvases keep them as first-class
    dashboards after the merge, with no data loss and no re-authoring.
    """
    migrated = 0
    for doc in canvas_store.list():
        if page_store.get(doc.id) is not None:
            continue
        page_store.save(
            Page(
                id=doc.id,
                name=doc.name,
                layout_kind="canvas",
                device_ids=list(doc.device_ids),
                theme=doc.theme,
                style=doc.style,
                font=doc.font or None,
                canvas=doc.to_layout(),
            )
        )
        migrated += 1
    return migrated
