"""picture_gallery, folder-based image rotation + admin.

Ported from inky-dash's gallery plugin. A "folder" is either:
  * **Internal**, a subdirectory inside the plugin's data_dir. Images
    are uploaded via the admin UI.
  * **External**, a metadata pointer to an arbitrary host path. The
    plugin reads + serves images from there but never writes to it;
    uploads / deletes are rejected for external folders so we can't
    accidentally trash a user's actual photo library.

Folder metadata (label, external path) lives in ``.folders.json``
inside data_dir. Internal folders are real directories on disk.

Thumbnails are JPEG-cached under ``.thumb_cache/`` keyed by
``folder + filename + mtime`` so re-uploading the same name busts the
cache automatically.

Orientation classification is cached in ``.orientation_cache.json``
(same key shape) so the portrait/landscape/square filter doesn't
re-open every image on every render.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import random
import re
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import quote

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    url_for,
)
from PIL import Image, ImageOps, UnidentifiedImageError
from werkzeug.security import safe_join
from werkzeug.utils import secure_filename
from werkzeug.wrappers import Response

from app.image_upload import exif_size

# HEIC and HEIF (an iPhone's own format) are read from a folder like any other
# photo (#754), but no browser draws them, the renderer's included: every copy
# that leaves this plugin for one is a JPEG made from the file, which stays as
# it is on disk.
HEIF_SUFFIXES = frozenset({".heic", ".heif"})
ALLOWED_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}) | HEIF_SUFFIXES
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
_FOLDER_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
ROOT_FOLDER_VALUE = "_root"
META_FILE = ".folders.json"
THUMB_DIR = ".thumb_cache"
THUMB_SIZE = (320, 240)
# A cell-sized copy of an image bigger than the cell it is drawn in (a phone
# photo on an 800 x 480 tag). Never enlarged, and an image already the cell's
# size (pre-dithered artwork) is served untouched.
SIZED_DIR = ".sized"
SIZED_JPEG_QUALITY = 90
SIZED_MAX_EDGE = 8192
RENDITION_DIR = ".render_cache"
ORIENT_CACHE_FILE = ".orientation_cache.json"
SQUARE_TOLERANCE = 0.05
_UNROUTABLE_NAME_RE = re.compile(r"[\ud800-\udfff]")


# ----- data_dir + metadata --------------------------------------------


def _data_dir() -> Path:
    registry = current_app.config["PLUGIN_REGISTRY"]
    plugin = registry.get("picture_gallery")
    if plugin is None:
        raise RuntimeError("picture_gallery plugin not registered")
    path: Path = plugin.data_dir
    return path


def _meta_path(data_dir: Path) -> Path:
    return data_dir / META_FILE


def _load_meta(data_dir: Path) -> dict[str, dict[str, Any]]:
    path = _meta_path(data_dir)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_meta(data_dir: Path, meta: dict[str, dict[str, Any]]) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    tmp = _meta_path(data_dir).with_suffix(".json.tmp")
    tmp.write_text(json.dumps(meta, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, _meta_path(data_dir))


# ----- folder resolution ----------------------------------------------


def _folder_path(folder_name: str, data_dir: Path) -> Path | None:
    if not folder_name or folder_name == ROOT_FOLDER_VALUE:
        return data_dir
    if not _FOLDER_NAME_RE.match(folder_name):
        return None
    meta = _load_meta(data_dir).get(folder_name, {})
    if meta.get("external_path"):
        try:
            return Path(meta["external_path"]).expanduser().resolve()
        except OSError:
            return None
    return data_dir / folder_name


def _is_external(folder_name: str, data_dir: Path) -> bool:
    if not folder_name or folder_name == ROOT_FOLDER_VALUE:
        return False
    return bool(_load_meta(data_dir).get(folder_name, {}).get("external_path"))


def _list_images(folder: Path | None) -> list[Path]:
    if folder is None or not folder.exists() or not folder.is_dir():
        return []
    try:
        return sorted(
            p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in ALLOWED_SUFFIXES
        )
    except (PermissionError, OSError):
        return []


def _list_internal_folders(data_dir: Path) -> list[str]:
    if not data_dir.exists():
        return []
    return sorted(
        p.name
        for p in data_dir.iterdir()
        if p.is_dir() and _FOLDER_NAME_RE.match(p.name) and not p.name.startswith(".")
    )


def _restore_missing_internal_dirs(data_dir: Path) -> None:
    """Recreate the directory of every internal folder ``.folders.json``
    knows about. A backup keeps ``.folders.json`` but not the photos, and a
    zip holds no empty directories, so importing one on another server
    left folders that were listed nowhere yet blocked their own names
    (#355). They come back empty, ready for the photos again."""
    for name, entry in _load_meta(data_dir).items():
        if entry.get("external_path") or not _FOLDER_NAME_RE.match(name):
            continue
        path = data_dir / name
        if not path.exists():
            with contextlib.suppress(OSError):
                path.mkdir(parents=True)


def _all_folder_names(data_dir: Path) -> list[str]:
    _restore_missing_internal_dirs(data_dir)
    internal = set(_list_internal_folders(data_dir))
    meta = _load_meta(data_dir)
    external = {n for n, m in meta.items() if m.get("external_path")}
    return sorted(internal | external)


# ----- thumbnails -----------------------------------------------------


def _thumb_path(data_dir: Path, folder_name: str, filename: str, source: Path) -> Path:
    try:
        mtime = int(source.stat().st_mtime)
    except OSError:
        mtime = 0
    safe = re.sub(r"[^a-zA-Z0-9._-]", "_", filename)
    return data_dir / THUMB_DIR / f"{folder_name}__{safe}__{mtime}.jpg"


def _thumb_version(source: Path) -> str:
    """Cache-busting token for a thumbnail URL: changes when the source file
    is replaced, even under the same name."""
    try:
        st = source.stat()
    except OSError:
        return "0"
    return f"{int(st.st_mtime)}-{st.st_size}"


def thumb_version(folder: str, filename: str) -> str:
    """Public: the ``v`` query value for one image's thumbnail URL ("0" when
    the file can't be resolved)."""
    source = resolve_image_path(folder, filename)
    return _thumb_version(source) if source is not None else "0"


def _size(ctx: dict[str, Any], prefix: str) -> tuple[int, int]:
    try:
        return int(ctx.get(f"{prefix}_w") or 0), int(ctx.get(f"{prefix}_h") or 0)
    except (TypeError, ValueError, OverflowError):
        return 0, 0


def _cell_size_query(ctx: dict[str, Any]) -> str:
    """``?w=&h=`` for the cell being drawn, or "" when the host didn't say."""
    w, h = _size(ctx, "cell")
    return f"?w={w}&h={h}" if w > 0 and h > 0 else ""


def _target_size(raw_w: str | None, raw_h: str | None) -> tuple[int, int] | None:
    try:
        w, h = int(raw_w or 0), int(raw_h or 0)
    except ValueError:
        return None
    if w <= 0 or h <= 0:
        return None
    return min(w, SIZED_MAX_EDGE), min(h, SIZED_MAX_EDGE)


def _source_stamp(stat: os.stat_result) -> list[int]:
    return [stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino]


def _sized_path(data_dir: Path, source: Path, target: tuple[int, int] | None) -> Path:
    # Equal-sized panes must not share pixels across similar names or
    # replacements that preserve timestamps. Match the orientation cache.
    identity = hashlib.sha256(os.fsencode(source))
    with contextlib.suppress(OSError):
        identity.update(str(_source_stamp(source.stat())).encode())
    stem = identity.hexdigest()
    size = f"{target[0]}x{target[1]}" if target else "full"
    return data_dir / SIZED_DIR / f"{stem}__{size}"


def _with_ext(stem: Path, ext: str) -> Path:
    """``stem`` with ``ext`` added. Not ``with_suffix``: the stem holds the
    image's own name, dot and all, and ``with_suffix`` cut it at that dot,
    taking the date and the size off the end. Every size of an image then
    shared one copy, and a replaced file kept the copy made from the old one."""
    return stem.parent / (stem.name + ext)


def _ensure_sized(
    source: Path, dest_stem: Path, target: tuple[int, int] | None, *, always: bool = False
) -> Path | None:
    """A copy of ``source`` just covering ``target``, or None to serve the
    file itself: it is no bigger than the cell (so nothing to gain, and
    pre-dithered artwork keeps its exact pixels) or Pillow can't read it.

    ``always`` is for a file no browser can draw (HEIC): a copy is made
    whatever its size, at the file's own size when there is no ``target`` or
    the cell is larger, and None then means only that it could not be read."""
    for suffix in (".jpg", ".png"):
        if _with_ext(dest_stem, suffix).exists():
            return _with_ext(dest_stem, suffix)
    try:
        with Image.open(source) as opened:
            fmt = opened.format
            width, height = exif_size(opened)
            scale = max(target[0] / width, target[1] / height) if target else 1.0
            if scale > 0.98:
                if not always:
                    return None
                scale = 1.0
            size = (max(1, round(width * scale)), max(1, round(height * scale)))
            # JPEG/MPO can shrink in the decoder, before EXIF rotation loads
            # the pixels. Keep the final size based on the original header.
            raw_size = size[::-1] if opened.getexif().get(274) in (5, 6, 7, 8) else size
            opened.draft(None, raw_size)
            ImageOps.exif_transpose(opened, in_place=True)
            dest_stem.parent.mkdir(parents=True, exist_ok=True)
            photo = fmt in ("JPEG", "MPO", "HEIF", "WEBP")
            dest = _with_ext(dest_stem, ".jpg" if photo else ".png")
            tmp = dest.with_suffix(dest.suffix + ".tmp")
            resized = (
                opened.copy() if scale == 1.0 else opened.resize(size, Image.Resampling.LANCZOS)
            )
            with resized as img:
                if photo:
                    with img.convert("RGB") as rgb:
                        rgb.save(tmp, format="JPEG", quality=SIZED_JPEG_QUALITY, optimize=True)
                else:
                    img.save(tmp, format="PNG", optimize=True)
            os.replace(tmp, dest)
            return dest
    except (OSError, UnidentifiedImageError, ValueError, ZeroDivisionError):
        return None


def _ensure_thumbnail(source: Path, dest: Path) -> Path | None:
    if dest.exists():
        return dest
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(source) as opened:
            target = THUMB_SIZE[::-1] if opened.getexif().get(274) in (5, 6, 7, 8) else THUMB_SIZE
            opened.draft(None, target)
            ImageOps.exif_transpose(opened, in_place=True)
            opened.thumbnail(THUMB_SIZE, Image.Resampling.LANCZOS)
            tmp = dest.with_suffix(dest.suffix + ".tmp")
            if opened.mode not in ("RGB", "L"):
                with opened.convert("RGB") as rgb:
                    rgb.save(tmp, format="JPEG", quality=78, optimize=True)
            else:
                opened.save(tmp, format="JPEG", quality=78, optimize=True)
            os.replace(tmp, dest)
        return dest
    except (OSError, UnidentifiedImageError, ValueError):
        return None


# ----- full-size renditions -------------------------------------------
#
# A PNG copy of an image whose stored format a consumer can't take. The
# Gallery accepts BMP and GIF (pre-dithered artwork arrives as BMP, see
# #117) and the Web UI serves them as-is, but the Companion contract's
# media types don't cover either. Rather than hide those files from the
# app, it gets a rendition: same pixels, a format everything reads, and
# the stored file untouched.
#
# Cached beside the thumbnails and keyed the same way (folder + filename
# + mtime), so re-saving an image busts it automatically.


def _rendition_path(data_dir: Path, folder_name: str, filename: str, source: Path) -> Path:
    try:
        mtime = int(source.stat().st_mtime)
    except OSError:
        mtime = 0
    safe = re.sub(r"[^a-zA-Z0-9._-]", "_", filename)
    return data_dir / RENDITION_DIR / f"{folder_name}__{safe}__{mtime}.png"


def _ensure_rendition(source: Path, dest: Path) -> Path | None:
    if dest.exists():
        return dest
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(source) as img:
            # First frame only for an animated GIF: the contract has no
            # notion of an animation, and a still is what a panel renders.
            oriented = ImageOps.exif_transpose(img) or img
            if oriented.mode in ("P", "PA"):
                oriented = oriented.convert("RGBA" if "transparency" in oriented.info else "RGB")
            elif oriented.mode not in ("RGB", "RGBA", "L", "LA"):
                oriented = oriented.convert("RGB")
            tmp = dest.with_suffix(dest.suffix + ".tmp")
            oriented.save(tmp, format="PNG", optimize=True)
            os.replace(tmp, dest)
        return dest
    except (OSError, UnidentifiedImageError, ValueError):
        return None


# ----- orientation cache ---------------------------------------------


def _orient_cache_path(data_dir: Path) -> Path:
    return data_dir / ORIENT_CACHE_FILE


def _load_orient_cache(data_dir: Path) -> dict[str, dict[str, Any]]:
    path = _orient_cache_path(data_dir)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_orient_cache(data_dir: Path, cache: dict[str, dict[str, Any]]) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    tmp = _orient_cache_path(data_dir).with_suffix(".json.tmp")
    with contextlib.suppress(OSError):
        tmp.write_text(json.dumps(cache, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, _orient_cache_path(data_dir))


def _orientation_of(source: Path) -> tuple[int, int, str] | None:
    try:
        with Image.open(source) as img:
            w, h = exif_size(img)
    except (OSError, UnidentifiedImageError, ValueError, Image.DecompressionBombError):
        return None
    if h == 0:
        return None
    ratio = w / h
    if abs(ratio - 1.0) <= SQUARE_TOLERANCE:
        orient = "square"
    elif ratio > 1:
        orient = "landscape"
    else:
        orient = "portrait"
    return w, h, orient


def _filter_by_orientation(
    images: list[Path],
    folder_segment: str,
    desired: str | frozenset[str],
    data_dir: Path,
    *,
    first_only: bool = False,
) -> list[Path]:
    wanted = frozenset([desired]) if isinstance(desired, str) else desired
    cache = _load_orient_cache(data_dir)
    dirty = False
    kept: list[Path] = []
    for p in images:
        try:
            stat = p.stat()
            mtime = int(stat.st_mtime)
        except OSError:
            continue
        key = f"{folder_segment}/{p.name}"
        entry = cache.get(key)
        # Split partners must still match after an external sync that kept
        # the previous timestamp. Legacy entries are refreshed on first use.
        stamp = _source_stamp(stat)
        if not entry or entry.get("mtime") != mtime or (first_only and entry.get("stamp") != stamp):
            measured = _orientation_of(p)
            if measured is None:
                continue
            w, h, orient = measured
            entry = {"mtime": mtime, "w": w, "h": h, "orientation": orient}
            entry["stamp"] = stamp
            cache[key] = entry
            dirty = True
        if entry["orientation"] in wanted:
            kept.append(p)
            if first_only:
                break
    if dirty:
        _save_orient_cache(data_dir, cache)
    return kept


def _split_partner(
    primary: Path,
    images: list[Path],
    folder_segment: str,
    data_dir: Path,
    size: tuple[int, int],
    sequential: bool,
) -> tuple[str, Path] | None:
    """Look for a second picture only when the first is opposite to the cell."""
    w, h = size
    if len(images) < 2 or w <= 0 or h <= 0 or abs(w / h - 1) <= SQUARE_TOLERANCE:
        return None
    desired = "portrait" if w > h else "landscape"
    measured = _orientation_of(primary)
    if measured is None or measured[2] != desired:
        return None

    # A mate never consumes a second cursor position. In sequential mode
    # look ahead in folder order and wrap once, including for previews.
    index = images.index(primary)
    candidates = images[index + 1 :] + images[:index]
    if not sequential:
        random.shuffle(candidates)
    mates = _filter_by_orientation(candidates, folder_segment, desired, data_dir, first_only=True)
    if not mates:
        return None
    return ("row" if w > h else "column"), mates[0]


# Mirrors ``DEVICE_ID_RE`` in app/device_service.py: registry ids are lower
# case, start with a letter, and carry only letters, digits, ``_`` and ``-``.
_DEVICE_TOKEN_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")


def _frame_shape(options: dict[str, Any], ctx: dict[str, Any]) -> str | None:
    """The shape ``auto`` / ``frame`` keep pictures of: the cell's, for
    ``frame`` always and for ``auto`` only when the dashboard is on both
    portrait and landscape frames (``ctx["frame_shapes"]``). None means no
    filter."""
    orientation = (options.get("orientation") or "any").lower()
    if orientation == "auto":
        shapes = set(ctx.get("frame_shapes") or ())
        if not {"landscape", "portrait"} <= shapes:
            return None
    elif orientation != "frame":
        return None
    w = int(ctx.get("cell_w") or 0) or int(ctx.get("panel_w") or 0)
    h = int(ctx.get("cell_h") or 0) or int(ctx.get("panel_h") or 0)
    if w > h:
        return "landscape"
    if h > w:
        return "portrait"
    return None


def _shown_images(
    images: list[Path],
    folder_segment: str,
    options: dict[str, Any],
    ctx: dict[str, Any],
    data_dir: Path,
) -> tuple[list[Path], str]:
    """``(the pictures this render picks from, the shape they were narrowed
    to or "any")``. Portrait / Landscape / Square keep that shape (none left
    is the caller's error); Auto and Match the frame keep the frame's shape
    and square pictures, or every picture when none have it."""
    orientation = (options.get("orientation") or "any").lower()
    if orientation in ("portrait", "landscape", "square"):
        return _filter_by_orientation(images, folder_segment, orientation, data_dir), orientation
    shape = _frame_shape(options, ctx) if orientation in ("auto", "frame") else None
    if shape:
        matching = _filter_by_orientation(
            images, folder_segment, frozenset({shape, "square"}), data_dir
        )
        if matching:
            return matching, shape
    return images, "any"


def shown_files(
    folder: str, names: list[str], options: dict[str, Any], ctx: dict[str, Any]
) -> list[str]:
    """Of ``names`` in ``folder``, the ones a render with these options and
    ``ctx`` picks from, in order: what the Lineups page lists for a frame."""
    data_dir = _data_dir()
    names = [name for name in names if not _UNROUTABLE_NAME_RE.search(name)]
    path = _folder_path(folder, data_dir)
    if path is None:
        return names
    images = [path / name for name in names]
    shown, _shape = _shown_images(
        images, folder if folder else ROOT_FOLDER_VALUE, options, ctx, data_dir
    )
    return [p.name for p in shown]


def _cursor_token(device_id: str) -> str:
    """A filename-safe token for a device id.

    A registry id already satisfies the regex above, and it is used as-is so
    the cursor file names the panel it belongs to: an operator who wants one
    panel to restart its album can delete ``.sequential_index_<folder>_<id>``.
    Anything else lands in a path without having been validated, so it is
    hashed rather than sanitised: a substitution scheme has to be audited for
    what it lets through, and a hex digest has nothing to let through.
    """
    if _DEVICE_TOKEN_RE.match(device_id):
        return device_id
    return hashlib.sha256(device_id.encode("utf-8")).hexdigest()[:12]


def _read_cursor(path: Path) -> int | None:
    try:
        return int(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None


# ----- widget contract: fetch + choices ------------------------------


def fetch(
    options: dict[str, Any], settings: dict[str, Any], *, ctx: dict[str, Any]
) -> dict[str, Any]:
    del settings
    data_dir = Path(ctx["data_dir"])
    folder_name = options.get("folder") or ""
    folder = _folder_path(folder_name, data_dir)
    # A linked POSIX folder can expose undecodable bytes as surrogate
    # characters. They cannot travel through the widget's UTF-8 image route.
    images = [p for p in _list_images(folder) if not _UNROUTABLE_NAME_RE.search(p.name)]
    if not images:
        return {
            "error": f"No images in '{folder_name or ROOT_FOLDER_VALUE}'. "
            "Add some at Settings → Widgets → Gallery.",
            "url": None,
        }

    folder_segment = folder_name if folder_name else ROOT_FOLDER_VALUE
    # ``file`` is not a manifest option: the Lineups page's per-item Push
    # (app/step_items.py) pins one photo by name so a render shows exactly
    # the picture that was chosen. It skips the orientation filter and never
    # moves the album's cursor.
    split = (options.get("orientation") or "any").lower() == "splitview"
    pinned = str(options.get("file") or "")
    if pinned:
        match = next((p for p in images if p.name == pinned), None)
        if match is not None:
            return {
                "url": f"/plugins/picture_gallery/folders/{folder_segment}/{quote(match.name)}"
                + _cell_size_query(ctx),
                "filename": match.name,
                "folder": folder_segment,
                "count": len(images),
            }
        if split or _UNROUTABLE_NAME_RE.search(pinned):
            return {"error": "The pinned photo is no longer available.", "url": None}
    images, orientation = _shown_images(images, folder_segment, options, ctx, data_dir)
    if not images:
        return {
            "error": f"No {orientation} images in '{folder_name or ROOT_FOLDER_VALUE}'.",
            "url": None,
        }

    mode = options.get("mode", "random")
    if mode == "sequential":
        suffix = f"_{orientation}" if orientation != "any" else ""
        if split:
            suffix = ".splitview"
        # The cursor is per device (#209). Keyed by folder and orientation
        # alone it was global: two dashboards pointing at the same folder
        # shared one position and each advanced it, so a panel woken between
        # the other's renders skipped whatever they consumed. The composer
        # supplies ``target_device_id`` because plugin.json declares
        # ``render.per_device_id``, so each panel walks the album at its own
        # pace.
        #
        # That manifest flag is not a "hand me the device id" switch. It
        # makes the push pipeline (``_page_needs_per_device_render`` in
        # app/push.py) compose and capture every page carrying this widget
        # once per bound device instead of once per panel group, in every
        # mode: a page bound to three same-size panels renders three times,
        # every other widget on it fetches three times, and same-panel
        # devices in random mode no longer share a photo. Accepted here
        # because the fan-out is the mechanism the fix needs; copy the flag
        # into another manifest only if that cost is wanted.
        #
        # No device id means no device to walk for: an unbound or
        # virtual-panel render keeps the shared cursor it has always used,
        # which is also what every album file written before this change is
        # keyed as. A device's first render seeds from that shared file, so
        # upgrading carries on from where the album was rather than
        # restarting it at the first photo.
        shared_file = data_dir / f".sequential_index_{folder_segment}{suffix}"
        device_id = str(ctx.get("target_device_id") or "")
        if device_id:
            idx_file = shared_file.with_name(f"{shared_file.name}_{_cursor_token(device_id)}")
        else:
            idx_file = shared_file
        current = _read_cursor(idx_file)
        if current is None and idx_file != shared_file:
            current = _read_cursor(shared_file)
        if current is None:
            current = -1
        next_idx = (current + 1) % len(images)
        # Only a render headed for a panel moves the album on. Opening the
        # editor, hovering a card on the dashboards list, or probing the
        # widget all call fetch() too, and each one used to consume a photo
        # the panel then never showed (#209). A preview shows what the panel
        # will paint next, which is the same image the position already
        # points at.
        if ctx.get("preview"):
            chosen = images[next_idx]
        else:
            with contextlib.suppress(OSError):
                idx_file.write_text(str(next_idx), encoding="utf-8")
            chosen = images[next_idx]
    else:
        chosen = random.choice(images)

    base = f"/plugins/picture_gallery/folders/{folder_segment}/"
    query = _cell_size_query(ctx)
    result: dict[str, Any] = {
        "url": base + quote(chosen.name) + query,
        "filename": chosen.name,
        "folder": folder_segment,
        "count": len(images),
    }
    if split:
        w, h = _size(ctx, "cell")
        if w <= 0 or h <= 0:
            w, h = _size(ctx, "panel")
        pair = _split_partner(
            chosen, images, folder_segment, data_dir, (w, h), mode == "sequential"
        )
        if pair:
            layout, mate = pair
            value = options.get("pair_gap")
            try:
                gap = min(100, max(0, float(2 if value is None else value)))
            except (TypeError, ValueError, OverflowError):
                gap = 0
            # Match the rendered gap cap and round up for fractional panes.
            axis = w if layout == "row" else h
            edge = math.ceil((axis - min(gap, axis / 2)) / 2)
            pane_w, pane_h = (edge, h) if layout == "row" else (w, edge)
            pane = f"?w={pane_w}&h={pane_h}"
            # Center crops at native resolution, even after one pane fails.
            if options.get("scale") == "center":
                pane = query = ""
                result["url"] = base + quote(chosen.name)
            result.update(
                pair_layout=layout,
                pair_gap=gap,
                pair_primary_url=base + quote(chosen.name) + pane,
                pair_mate_url=base + quote(mate.name) + pane,
                pair_mate_full_url=base + quote(mate.name) + query,
                pair_filename=mate.name,
            )
    return result


def choices(name: str) -> list[dict[str, Any]]:
    if name != "folders":
        return []
    data_dir = _data_dir()
    out: list[dict[str, Any]] = []
    # Root pseudo-folder: only surface it when there are images loose in data_dir.
    root_has_images = any(
        p.is_file() and p.suffix.lower() in ALLOWED_SUFFIXES
        for p in (data_dir.iterdir() if data_dir.exists() else [])
    )
    if root_has_images:
        out.append({"value": ROOT_FOLDER_VALUE, "label": "(root)"})
    meta = _load_meta(data_dir)
    for folder_name in _all_folder_names(data_dir):
        external = meta.get(folder_name, {}).get("external_path")
        count = len(_list_images(_folder_path(folder_name, data_dir)))
        suffix = " ↗" if external else ""
        out.append({"value": folder_name, "label": f"{folder_name} ({count}){suffix}"})
    if not out:
        out.append({"value": "", "label": "(no folders yet)"})
    return out


def resolve_image_path(folder: str, filename: str) -> Path | None:
    """Map (folder, filename) to an on-disk image path, or None. Public so
    the Send page can resolve a gallery image to push. ``safe_join`` lets
    spaces / unicode round-trip while still rejecting traversal attempts."""
    target_dir = _folder_path(folder, _data_dir())
    if target_dir is None or not target_dir.exists() or not target_dir.is_dir():
        return None
    joined = safe_join(str(target_dir), filename)
    if joined is None:
        return None
    path = Path(joined)
    if not path.is_file() or path.suffix.lower() not in ALLOWED_SUFFIXES:
        return None
    return path


def list_folder_files(folder: str) -> list[str]:
    """Public: a folder's image filenames in natural (filename) sort. Used by
    the offline-album producer (#177) to enumerate an album's frames. Empty for
    an unknown / empty folder."""
    data_dir = _data_dir()
    if folder and folder != ROOT_FOLDER_VALUE and not _FOLDER_NAME_RE.match(folder):
        return []
    return [p.name for p in _list_images(_folder_path(folder, data_dir))]


def list_folder_stamps(folder: str) -> dict[str, str]:
    """Public: ``filename -> "size:mtime_ns"`` for a folder's images, in the
    same order as :func:`list_folder_files`, from one scan of the folder with
    one stat a file. The offline-album producer uses it to tell that a file
    was replaced under the same name (#684) without reading any image."""
    data_dir = _data_dir()
    if folder and folder != ROOT_FOLDER_VALUE and not _FOLDER_NAME_RE.match(folder):
        return {}
    target = _folder_path(folder, data_dir)
    if target is None:
        return {}
    found: dict[str, str] = {}
    try:
        with os.scandir(target) as entries:
            for entry in entries:
                if Path(entry.name).suffix.lower() not in ALLOWED_SUFFIXES:
                    continue
                try:
                    if not entry.is_file():
                        continue
                    st = entry.stat()
                except OSError:
                    continue
                found[entry.name] = f"{st.st_size}:{st.st_mtime_ns}"
    except OSError:
        return {}
    return {p.name: found[p.name] for p in sorted(target / name for name in found)}


# ----- storage adapter (public, for the Companion API) ----------------
#
# The Companion Gallery surface (#225) reads and writes the same storage
# the admin pages do, but must not call the admin routes: those are
# browser forms with redirects, flash messages, and filename identity,
# and they change shape as the plugin does. These functions are the
# contract between the plugin's storage and anything outside it.


def folder_names() -> list[str]:
    """Every addressable folder, root first then internal + external by
    name. Root is the plugin's own data_dir, always present."""
    return [ROOT_FOLDER_VALUE, *_all_folder_names(_data_dir())]


def folder_exists(folder: str) -> bool:
    # An empty name is not root. ``_folder_path`` treats the two the same
    # for the render path's convenience, which would let an outside caller
    # address root by a second name it never minted.
    if not folder:
        return False
    if folder == ROOT_FOLDER_VALUE:
        return True
    path = _folder_path(folder, _data_dir())
    return path is not None and path.is_dir()


def folder_is_external(folder: str) -> bool:
    """External folders point at an arbitrary host directory. Read-only:
    the plugin serves from them but never writes, so an upload can't
    scribble on somebody's actual photo library."""
    return _is_external(folder, _data_dir())


def folder_label(folder: str) -> str:
    if folder == ROOT_FOLDER_VALUE:
        return "(root)"
    meta = _load_meta(_data_dir()).get(folder, {})
    label = meta.get("label")
    return str(label) if isinstance(label, str) and label.strip() else folder


def normalize_folder_name(raw: str) -> str | None:
    """Fold a user-supplied display name into a storage folder name, or
    None when nothing usable survives.

    Folder names are the on-disk directory names, so the plugin's own
    regex is the authority: lowercase, digits, ``-`` and ``_``, starting
    on an alphanumeric. Normalising here rather than rejecting means a
    phone keyboard's "Summer 2026" lands as ``summer-2026`` instead of a
    validation error the operator has to guess their way out of."""
    folded = re.sub(r"[^a-z0-9_-]+", "-", raw.strip().lower()).strip("-_")
    folded = re.sub(r"-{2,}", "-", folded)[:64].strip("-_")
    return folded if folded and _FOLDER_NAME_RE.match(folded) else None


def create_internal_folder(folder: str) -> bool:
    """Create an internal folder. False when it already exists (internal
    or external) or the name isn't a legal folder name. Never links an
    external path: that stays an admin-only action, since it hands the
    plugin a host directory to read."""
    if not _FOLDER_NAME_RE.match(folder):
        return False
    data_dir = _data_dir()
    meta = _load_meta(data_dir)
    if folder in meta or (data_dir / folder).exists():
        return False
    (data_dir / folder).mkdir(parents=True)
    meta[folder] = {"label": folder, "external_path": None}
    _save_meta(data_dir, meta)
    return True


def image_target_dir(folder: str) -> Path | None:
    """Writable directory for a folder, or None when it doesn't exist or
    doesn't accept writes."""
    if folder_is_external(folder):
        return None
    target = _folder_path(folder, _data_dir())
    if target is None or not target.is_dir():
        return None
    return target


def thumbnail_path(folder: str, filename: str) -> Path | None:
    """Cached JPEG thumbnail for one image, generating it on first ask.
    None when the image is unreadable."""
    source = resolve_image_path(folder, filename)
    if source is None:
        return None
    return _ensure_thumbnail(source, _thumb_path(_data_dir(), folder, filename, source))


def rendition_path(folder: str, filename: str) -> Path | None:
    """Cached full-size PNG copy of one image, generating it on first
    ask. None when the image is unreadable.

    For consumers that can't take the stored format. The stored file is
    never touched, so the Web UI keeps serving the original."""
    source = resolve_image_path(folder, filename)
    if source is None:
        return None
    return _ensure_rendition(source, _rendition_path(_data_dir(), folder, filename, source))


def jpeg_copy_path(folder: str, filename: str) -> Path | None:
    """Cached full-size JPEG copy of a HEIC or HEIF image, made on first ask.
    None when the image is unreadable. For consumers that can't take the
    stored format; the stored file is never touched."""
    source = resolve_image_path(folder, filename)
    if source is None:
        return None
    data_dir = _data_dir()
    return _ensure_sized(source, _sized_path(data_dir, source, None), None, always=True)


def allowed_suffixes() -> frozenset[str]:
    return ALLOWED_SUFFIXES


# ----- offline album authoring (#177) ---------------------------------


def _bindable_devices() -> list[dict[str, Any]]:
    """Device instances an offline album can be bound to, each carrying
    the computed frame-cache support state that decides whether it can
    actually play one.

    Every registered instance is listed rather than filtered: a target
    that has simply not checked in yet is not the same as one that
    reported no storage, and hiding either leaves an operator wondering
    where their display went. Only ``unsupported`` is refused, since
    that's the one state we have evidence for; ``unknown`` stays
    selectable with a caveat, so a display that happens to be asleep
    during setup can still be bound (#225)."""
    reg = current_app.config.get("DEVICE_REGISTRY")
    if reg is None:
        return []
    from app.device_capability import FRAME_CACHE, capability_support, support_note

    status_cache = current_app.config.get("DEVICE_STATUS") or {}
    out: list[dict[str, Any]] = []
    for dev in sorted(reg.devices.values(), key=lambda d: d.name.lower()):
        if dev.kind_of is None:
            continue
        support = capability_support(dev, status_cache.get(dev.id), FRAME_CACHE)
        out.append(
            {
                "id": dev.id,
                "label": dev.display_name,
                "state": support["state"],
                "selectable": support["state"] != "unsupported",
                "note": support_note(support),
            }
        )
    return out


def _album_for_folder(folder: str) -> Any | None:
    """The saved album whose id is this folder, or None. One album per folder."""
    store = current_app.config.get("ALBUM_STORE")
    return store.get(folder) if store is not None else None


# ----- admin blueprint ------------------------------------------------


# Read-only image serving, declared safe for a loopback render with no session
# (see app/auth.py). The widget's data payload hands the panel an <img src>
# pointing at ``serve_image``, so without this the renderer's fetch is refused
# and every gallery photo on a panel comes back broken. Nothing that writes,
# deletes, or reaches the network belongs in this list.
RENDER_SAFE_ENDPOINTS: tuple[str, ...] = (
    "picture_gallery_admin.serve_image",
    "picture_gallery_admin.serve_thumbnail",
)


def blueprint() -> Blueprint:
    bp = Blueprint("picture_gallery_admin", __name__, template_folder="templates")

    # ----- image serving routes -----

    @bp.get("/folders/<folder>/<path:filename>")
    def serve_image(folder: str, filename: str) -> Any:
        data_dir = _data_dir()
        target_dir = _folder_path(folder, data_dir)
        if target_dir is None or not target_dir.exists() or not target_dir.is_dir():
            abort(404)
        target = _target_size(request.args.get("w"), request.args.get("h"))
        source_str = safe_join(str(target_dir), filename)
        source = Path(source_str) if source_str is not None else None
        readable = (
            source is not None and source.is_file() and source.suffix.lower() in ALLOWED_SUFFIXES
        )
        if readable and source is not None and source.suffix.lower() in HEIF_SUFFIXES:
            # Never the file itself: nothing that asks here can draw it.
            copy = _ensure_sized(source, _sized_path(data_dir, source, target), target, always=True)
            if copy is None:
                abort(404)
            return send_file(copy, conditional=True)
        if target is not None and readable and source is not None:
            sized = _ensure_sized(source, _sized_path(data_dir, source, target), target)
            if sized is not None:
                return send_file(sized, conditional=True)
        return send_from_directory(target_dir, filename)

    @bp.get("/folders/<folder>/<path:filename>/thumb")
    def serve_thumbnail(folder: str, filename: str) -> Any:
        data_dir = _data_dir()
        target_dir = _folder_path(folder, data_dir)
        if target_dir is None or not target_dir.exists() or not target_dir.is_dir():
            abort(404)
        source_str = safe_join(str(target_dir), filename)
        if source_str is None:
            abort(404)
        source = Path(source_str)
        if not source.is_file() or source.suffix.lower() not in ALLOWED_SUFFIXES:
            abort(404)
        thumb = _thumb_path(data_dir, folder, filename, source)
        result = _ensure_thumbnail(source, thumb)
        if result is None:
            # Thumbnail generation failed, unreadable file (locked, or a
            # OneDrive/cloud "online-only" placeholder), or a format Pillow
            # won't decode. Try the original, but never 500 on a single bad
            # image: a thumbnail that won't load is fine, the gallery just
            # skips it.
            try:
                return send_from_directory(target_dir, filename)
            except OSError:
                abort(404)
        response = send_file(result, mimetype="image/jpeg", conditional=True)
        if request.args.get("v"):
            # Versioned URLs (``?v=<mtime>-<size>``) change when the source
            # file does, so the browser can keep them for good.
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            # An unversioned link (old bookmark, stale page) can't tell a
            # replaced file from the original: always revalidate.
            response.headers["Cache-Control"] = "public, max-age=0, must-revalidate"
        return response

    # ----- admin pages -----

    @bp.get("/")
    def index() -> str:
        data_dir = _data_dir()
        folders = []
        meta = _load_meta(data_dir)
        # Surface a root pseudo-folder when there are loose images.
        root_imgs = [
            p
            for p in (data_dir.iterdir() if data_dir.exists() else [])
            if p.is_file() and p.suffix.lower() in ALLOWED_SUFFIXES
        ]
        if root_imgs:
            folders.append(
                {
                    "id": ROOT_FOLDER_VALUE,
                    "name": "(root)",
                    "image_count": len(root_imgs),
                    "external_path": None,
                }
            )
        for fname in _all_folder_names(data_dir):
            entry = meta.get(fname, {})
            folders.append(
                {
                    "id": fname,
                    "name": fname,
                    "image_count": len(_list_images(_folder_path(fname, data_dir))),
                    "external_path": entry.get("external_path"),
                }
            )
        return render_template("picture_gallery/index.html", folders=folders)

    @bp.post("/folders")
    def create_folder() -> Response:
        name = (request.form.get("name") or "").strip().lower()
        external_raw = (request.form.get("external_path") or "").strip()
        if not _FOLDER_NAME_RE.match(name):
            flash("Folder names must be lowercase letters, digits, hyphens or underscores.", "warn")
            return redirect(url_for("picture_gallery_admin.index"))
        data_dir = _data_dir()
        meta = _load_meta(data_dir)
        if name in meta or (data_dir / name).exists():
            flash(f"Folder '{name}' already exists.", "warn")
            return redirect(url_for("picture_gallery_admin.index"))
        if external_raw:
            ext = Path(external_raw).expanduser()
            try:
                ext_resolved = ext.resolve()
            except OSError:
                flash(f"Could not resolve external path: {external_raw}", "warn")
                return redirect(url_for("picture_gallery_admin.index"))
            if not ext_resolved.exists() or not ext_resolved.is_dir():
                flash(f"External path is not an existing directory: {ext_resolved}", "warn")
                return redirect(url_for("picture_gallery_admin.index"))
            meta[name] = {"label": name, "external_path": str(ext_resolved)}
            _save_meta(data_dir, meta)
            flash(f"Linked external folder '{name}' to {ext_resolved}.", "ok")
        else:
            (data_dir / name).mkdir(parents=True)
            meta[name] = {"label": name, "external_path": None}
            _save_meta(data_dir, meta)
            flash(f"Created folder '{name}'.", "ok")
        return redirect(url_for("picture_gallery_admin.show_folder", folder=name))

    @bp.get("/folders/<folder>")
    def show_folder(folder: str) -> str:
        data_dir = _data_dir()
        if folder != ROOT_FOLDER_VALUE and not _FOLDER_NAME_RE.match(folder):
            abort(404)
        target = _folder_path(folder, data_dir)
        if target is None:
            abort(404)
        images = _list_images(target)
        external = _is_external(folder, data_dir) if folder != ROOT_FOLDER_VALUE else False
        external_path = None
        if external:
            external_path = _load_meta(data_dir).get(folder, {}).get("external_path")
        album = _album_for_folder(folder)
        return render_template(
            "picture_gallery/folder.html",
            folder_id=folder,
            folder_name="(root)" if folder == ROOT_FOLDER_VALUE else folder,
            external=external,
            external_path=external_path,
            images=[{"name": p.name, "thumb_v": _thumb_version(p)} for p in images],
            allowed_exts=sorted(ALLOWED_SUFFIXES),
            max_upload_mb=MAX_UPLOAD_BYTES // (1024 * 1024),
            devices=_bindable_devices(),
            album=album,
        )

    @bp.post("/folders/<folder>/upload")
    def upload(folder: str) -> Response:
        data_dir = _data_dir()
        if folder != ROOT_FOLDER_VALUE and _is_external(folder, data_dir):
            flash("Uploads to external folders aren't allowed.", "warn")
            return redirect(url_for("picture_gallery_admin.show_folder", folder=folder))
        target_dir = _folder_path(folder, data_dir)
        if target_dir is None or not target_dir.exists() or not target_dir.is_dir():
            abort(404)
        files = request.files.getlist("file")
        if not files:
            flash("No files in upload.", "warn")
            return redirect(url_for("picture_gallery_admin.show_folder", folder=folder))
        saved, skipped = [], []
        for upload_file in files:
            if not upload_file or not upload_file.filename:
                continue
            safe = secure_filename(upload_file.filename)
            if not safe or Path(safe).suffix.lower() not in ALLOWED_SUFFIXES:
                skipped.append(upload_file.filename)
                continue
            blob = upload_file.read(MAX_UPLOAD_BYTES + 1)
            if len(blob) > MAX_UPLOAD_BYTES:
                skipped.append(f"{safe} (too large)")
                continue
            (target_dir / safe).write_bytes(blob)
            saved.append(safe)
        if saved:
            flash(f"Uploaded {len(saved)} image{'s' if len(saved) != 1 else ''}.", "ok")
        if skipped:
            flash(f"Skipped: {', '.join(skipped)}", "warn")
        return redirect(url_for("picture_gallery_admin.show_folder", folder=folder))

    def _resolve_existing_image(folder: str, filename: str) -> Path | None:
        return resolve_image_path(folder, filename)

    @bp.post("/folders/<folder>/images/<path:filename>/send")
    def send_image(folder: str, filename: str) -> Response:
        """Hand off to the Send page with this image pre-loaded so the user
        can pick which displays + fit mode to push with (rather than a blind
        push to every renderer). Kept as a redirect for back-compat; the
        gallery tiles now link straight to /send."""
        if _resolve_existing_image(folder, filename) is None:
            abort(404)
        return redirect(url_for("send.index", tab="gallery", g_folder=folder, g_file=filename))

    @bp.post("/folders/<folder>/images/<path:filename>/delete")
    def delete_image(folder: str, filename: str) -> Response:
        if folder != ROOT_FOLDER_VALUE and _is_external(folder, _data_dir()):
            flash("Deletes for external folders aren't allowed.", "warn")
            return redirect(url_for("picture_gallery_admin.show_folder", folder=folder))
        path = _resolve_existing_image(folder, filename)
        if path is None:
            abort(404)
        path.unlink()
        return redirect(url_for("picture_gallery_admin.show_folder", folder=folder))

    @bp.post("/folders/<folder>/delete")
    def delete_folder(folder: str) -> Response:
        data_dir = _data_dir()
        if folder == ROOT_FOLDER_VALUE:
            flash("Cannot delete the root folder.", "warn")
            return redirect(url_for("picture_gallery_admin.index"))
        meta = _load_meta(data_dir)
        if folder in meta and meta[folder].get("external_path"):
            del meta[folder]
            _save_meta(data_dir, meta)
            flash(f"Unlinked external folder '{folder}' (host files untouched).", "ok")
            return redirect(url_for("picture_gallery_admin.index"))
        target = data_dir / folder
        if not target.exists() or not target.is_dir() or target == data_dir:
            if folder in meta:
                del meta[folder]
                _save_meta(data_dir, meta)
            flash(f"Folder '{folder}' was already gone.", "warn")
            return redirect(url_for("picture_gallery_admin.index"))
        shutil.rmtree(target, ignore_errors=True)
        if folder in meta:
            del meta[folder]
            _save_meta(data_dir, meta)
        flash(f"Deleted folder '{folder}'.", "ok")
        return redirect(url_for("picture_gallery_admin.index"))

    @bp.post("/folders/<folder>/use-as-album")
    def use_as_album(folder: str) -> Response:
        """Turn this folder into an offline photo album (#177): save an Album
        bound to the picked device(s) so a storage-capable panel caches the
        rendered frames and plays them back locally. Contract:
        docs/dev/frame-cache.md. Re-submitting updates the folder's album."""
        from pydantic import ValidationError

        from app.state.album_model import Album

        if folder != ROOT_FOLDER_VALUE and not _FOLDER_NAME_RE.match(folder):
            abort(404)
        store = current_app.config.get("ALBUM_STORE")
        if store is None:
            flash("Album store is unavailable.", "warn")
            return redirect(url_for("picture_gallery_admin.show_folder", folder=folder))
        if not list_folder_files(folder):
            flash("This folder has no images to make an album from.", "warn")
            return redirect(url_for("picture_gallery_admin.show_folder", folder=folder))

        default_name = "Root album" if folder == ROOT_FOLDER_VALUE else folder
        name = (request.form.get("name") or "").strip() or default_name
        # A submitted target the form disabled (an open tab from before the
        # display last reported, a hand-crafted POST) is dropped rather than
        # saved: binding an album a device can never receive looks like it
        # worked and then silently does nothing (#225).
        selectable = {d["id"] for d in _bindable_devices() if d["selectable"]}
        submitted = [d for d in request.form.getlist("device_ids") if d]
        device_ids = [d for d in submitted if d in selectable]
        refused = len(submitted) - len(device_ids)
        fit = request.form.get("fit") or "fill"
        mode = request.form.get("mode") or "sequential"
        repeat = request.form.get("repeat") or "loop"
        try:
            interval_min = int(request.form.get("interval_min") or 30)
        except ValueError:
            interval_min = 30
        interval_s = max(60, min(interval_min * 60, 86_400))

        prev = store.get(folder)
        # A save replaces the whole record, so fields this form doesn't edit
        # are carried across rather than left to fall back to the model
        # defaults. An album can also be authored elsewhere (MCP, and the
        # Companion API once it lands), and those surfaces can set an explicit
        # frame order, disable an album, or pick an interval that isn't a whole
        # number of minutes. Renaming a folder's album here shouldn't silently
        # drop any of that.
        order = list(prev.order) if prev is not None else []
        enabled = prev.enabled if prev is not None else True
        # The field can only show whole minutes, so an unchanged one means "as
        # it was", not "round it to what I can see".
        if prev is not None and interval_min == prev.playback.interval_s // 60:
            interval_s = prev.playback.interval_s
        try:
            album = Album.model_validate(
                {
                    "id": folder,
                    "name": name,
                    "enabled": enabled,
                    "device_ids": device_ids,
                    "source_folder": folder,
                    "order": order,
                    "fit": fit,
                    "playback": {"mode": mode, "interval_s": interval_s, "repeat": repeat},
                }
            )
        except ValidationError:
            flash("Could not save the album: invalid playback settings.", "warn")
            return redirect(url_for("picture_gallery_admin.show_folder", folder=folder))
        # A display plays one cached collection at a time. Taking it off
        # whatever it's showing is a decision, so the form says which album
        # has it and lets the operator resubmit with "take over" rather than
        # quietly winning (discussion #230).
        from app.state.album_store import AlbumConflict

        try:
            store.upsert(album, replace=bool(request.form.get("replace_conflicts")))
        except AlbumConflict as conflict:
            names = {a.id: a.name for a in store.all()}
            listed = ", ".join(
                f"{did} is playing '{names.get(aid, aid)}'"
                for did, aid in sorted(conflict.claims.items())
            )
            flash(
                f"Not saved: {listed}. Tick 'Take over' to move those displays to this album.",
                "warn",
            )
            return redirect(url_for("picture_gallery_admin.show_folder", folder=folder))

        # Drop cached frames for every affected device (newly bound, still
        # bound, or just unbound) so the next manifest fetch re-renders with the
        # current order / fit / membership rather than serving stale frames.
        push = current_app.config.get("PUSH_MANAGER")
        if push is not None:
            affected = set(device_ids) | set(prev.device_ids if prev is not None else [])
            for dev_id in affected:
                with contextlib.suppress(Exception):
                    push.clear_album_cache(dev_id)

        count = len(device_ids)
        flash(
            f"Saved album '{name}', bound to {count} device{'' if count == 1 else 's'}.",
            "ok",
        )
        if refused:
            flash(
                f"Skipped {refused} display{'' if refused == 1 else 's'} that reported "
                "no frame cache; an offline album can't play there.",
                "warn",
            )
        if not enabled:
            # Nothing here can disable an album, so this one was turned off
            # elsewhere. Saying so beats a success message about displays it
            # isn't playing on.
            flash(
                "This album is disabled, so it isn't playing on the displays it's bound to.",
                "warn",
            )
        return redirect(url_for("picture_gallery_admin.show_folder", folder=folder))

    return bp
