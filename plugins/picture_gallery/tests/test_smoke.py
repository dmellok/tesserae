"""picture_gallery smoke: fetch + choices + admin blueprint endpoints,
all running against a real (empty) data_dir seeded by the test fixture."""

from __future__ import annotations

import errno
import importlib.util
import io
import os
import re
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from flask import Flask
from flask.testing import FlaskClient
from PIL import Image, ImageOps


def _load_server() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "gallery_server",
        Path(__file__).resolve().parents[1] / "server.py",
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (80, 60), (255, 200, 0)).save(buf, format="JPEG")
    return buf.getvalue()


def _seed_image(folder_path: Path, name: str, size=(80, 60)) -> Path:
    folder_path.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, (255, 200, 0))
    out = folder_path / name
    img.save(out, format="JPEG")
    return out


def test_fetch_empty_folder_returns_friendly_error(app: Flask) -> None:
    server = _load_server()
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    out = server.fetch(
        {"folder": ""},
        {},
        ctx={"data_dir": str(plugin.data_dir)},
    )
    assert out["url"] is None
    assert "No images" in out["error"]


def test_fetch_picks_a_seeded_image(app: Flask) -> None:
    server = _load_server()
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    _seed_image(plugin.data_dir, "cat.jpg")
    out = server.fetch(
        {"folder": ""},
        {},
        ctx={"data_dir": str(plugin.data_dir)},
    )
    assert out["url"].endswith("/cat.jpg")
    assert out["count"] == 1
    assert out["folder"] == "_root"


def test_choices_lists_folders(app: Flask) -> None:
    server = _load_server()
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    _seed_image(plugin.data_dir / "vacation", "beach.jpg")
    _seed_image(plugin.data_dir, "homepage.jpg")
    with app.test_request_context("/"):
        result = server.choices("folders")
    values = [c["value"] for c in result]
    assert "_root" in values
    assert "vacation" in values


def test_admin_index_page_loads(app: Flask, client: FlaskClient) -> None:
    with client.session_transaction() as sess:
        sess["authed"] = True
    resp = client.get("/plugins/picture_gallery/")
    assert resp.status_code == 200
    assert b"Gallery" in resp.data


def test_create_internal_folder_then_view_it(app: Flask, client: FlaskClient) -> None:
    with client.session_transaction() as sess:
        sess["authed"] = True
    resp = client.post(
        "/plugins/picture_gallery/folders",
        data={"name": "trips", "external_path": ""},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    # Folder page should now render
    resp2 = client.get("/plugins/picture_gallery/folders/trips")
    assert resp2.status_code == 200
    assert b"trips" in resp2.data


def test_an_imported_folder_without_its_directory_comes_back(
    app: Flask, client: FlaskClient
) -> None:
    # A backup carries .folders.json but neither the photos nor the empty
    # directories, so an import leaves the folder in the metadata only (#355).
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    plugin.data_dir.mkdir(parents=True, exist_ok=True)
    (plugin.data_dir / ".folders.json").write_text(
        '{"trips": {"label": "trips", "external_path": null}}', encoding="utf-8"
    )
    with client.session_transaction() as sess:
        sess["authed"] = True
    resp = client.get("/plugins/picture_gallery/")
    assert resp.status_code == 200
    assert b"trips" in resp.data
    assert (plugin.data_dir / "trips").is_dir()
    resp = client.post(
        "/plugins/picture_gallery/folders/trips/upload",
        data={"file": (io.BytesIO(_jpeg_bytes()), "beach.jpg")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 302
    assert (plugin.data_dir / "trips" / "beach.jpg").is_file()


def test_create_folder_rejects_bad_name(app: Flask, client: FlaskClient) -> None:
    with client.session_transaction() as sess:
        sess["authed"] = True
    resp = client.post(
        "/plugins/picture_gallery/folders",
        data={"name": "BAD NAME!", "external_path": ""},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    # No 'BAD NAME!' folder should exist
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    assert not (plugin.data_dir / "BAD NAME!").exists()


def test_serve_image_and_thumbnail(app: Flask, client: FlaskClient) -> None:
    with client.session_transaction() as sess:
        sess["authed"] = True
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    _seed_image(plugin.data_dir / "x", "tiny.jpg", size=(120, 90))
    resp = client.get("/plugins/picture_gallery/folders/x/tiny.jpg")
    try:
        assert resp.status_code == 200
        assert resp.headers["Content-Type"].startswith("image/")
        # Read the body so Flask closes the underlying send_file handle.
        assert resp.get_data()
    finally:
        resp.close()
    thumb = client.get("/plugins/picture_gallery/folders/x/tiny.jpg/thumb")
    try:
        assert thumb.status_code == 200
        assert thumb.headers["Content-Type"] == "image/jpeg"
        assert thumb.get_data()
    finally:
        thumb.close()


def _thumb_urls(client: FlaskClient, folder: str) -> list[str]:
    page = client.get(f"/plugins/picture_gallery/folders/{folder}")
    html = page.get_data(as_text=True)
    return re.findall(r'src="([^"]+/thumb[^"]*)"', html)


def test_thumbnail_url_is_versioned_and_changes_on_replace(app: Flask, client: FlaskClient) -> None:
    with client.session_transaction() as sess:
        sess["authed"] = True
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    path = _seed_image(plugin.data_dir / "x", "same.jpg", size=(120, 90))
    (before,) = _thumb_urls(client, "x")
    assert re.search(r"/same\.jpg/thumb\?v=\d+-\d+$", before)
    _seed_image(plugin.data_dir / "x", "same.jpg", size=(320, 240))
    os.utime(path, (path.stat().st_atime, path.stat().st_mtime + 10))
    (after,) = _thumb_urls(client, "x")
    assert after != before


def test_thumbnail_caching_depends_on_version(app: Flask, client: FlaskClient) -> None:
    with client.session_transaction() as sess:
        sess["authed"] = True
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    _seed_image(plugin.data_dir / "x", "c.jpg", size=(120, 90))
    (url,) = _thumb_urls(client, "x")
    versioned = client.get(url.replace("&amp;", "&"))
    bare = client.get("/plugins/picture_gallery/folders/x/c.jpg/thumb")
    full = client.get("/plugins/picture_gallery/folders/x/c.jpg")
    try:
        assert "immutable" in versioned.headers["Cache-Control"]
        assert "immutable" not in bare.headers["Cache-Control"]
        assert "must-revalidate" in bare.headers["Cache-Control"]
        assert "immutable" not in full.headers.get("Cache-Control", "")
        assert full.headers.get("ETag")
    finally:
        versioned.close()
        bare.close()
        full.close()


# -- sequential cursor (#209) -------------------------------------------


def _sequential(server, plugin, *, preview: bool, device: str | None = None) -> str:
    ctx = {"data_dir": str(plugin.data_dir)}
    if preview:
        ctx["preview"] = True
    if device is not None:
        ctx["target_device_id"] = device
    out = server.fetch({"folder": "", "mode": "sequential"}, {}, ctx=ctx)
    return str(out["filename"])


def test_a_panel_render_walks_the_album(app: Flask) -> None:
    server = _load_server()
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        _seed_image(plugin.data_dir, name)
    seen = [_sequential(server, plugin, preview=False) for _ in range(3)]
    assert sorted(seen) == ["a.jpg", "b.jpg", "c.jpg"], "each paint takes the next photo"


def test_a_preview_does_not_consume_a_photo(app: Flask) -> None:
    """Opening the editor, hovering a dashboard card, or probing the widget
    all call fetch(). Each one used to advance the album, so the panel then
    skipped whatever the preview ate."""
    server = _load_server()
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        _seed_image(plugin.data_dir, name)

    first_paint = _sequential(server, plugin, preview=False)
    previews = [_sequential(server, plugin, preview=True) for _ in range(4)]
    next_paint = _sequential(server, plugin, preview=False)

    # A preview shows what the panel will paint next, and stays there.
    assert len(set(previews)) == 1
    assert previews[0] != first_paint
    assert next_paint == previews[0], "the panel gets the photo the preview promised"


def test_client_maps_every_scale_choice_to_an_object_fit() -> None:
    # Issue #296: the Scale dropdown was declared in plugin.json but the
    # client never read it, so every choice rendered as Fill (the shared
    # .is-bleed cover rule). Keep the manifest choices and the client's
    # object-fit table in step.
    import json

    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((root / "plugin.json").read_text(encoding="utf-8"))
    scale = next(o for o in manifest["cell_options"] if o["name"] == "scale")
    client = (root / "client.js").read_text(encoding="utf-8")
    for choice in scale["choices"]:
        assert f'{choice["value"]}: "' in client, choice["value"]
    assert "opts.scale" in client
    assert "object-fit:${objectFit}" in client


def test_two_devices_walk_the_album_independently(app: Flask) -> None:
    """The half of #209 the preview guard does not cover.

    Keyed by folder and orientation alone, the cursor was global: two
    dashboards pointing at one folder shared a position and each advanced it,
    so a panel woken between the other's renders skipped whatever they
    consumed. Each device now has its own cursor.

    Asserted as the literal interleaved sequence: under the shared cursor
    kitchen, hallway, hallway, kitchen gave a, b, c, a.
    """
    server = _load_server()
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        _seed_image(plugin.data_dir, name)

    seen = [
        _sequential(server, plugin, preview=False, device=device)
        for device in ("kitchen", "hallway", "hallway", "kitchen")
    ]
    assert seen == ["a.jpg", "a.jpg", "b.jpg", "b.jpg"]


def test_one_devices_paints_do_not_move_another_devices_position(app: Flask) -> None:
    """The failure an operator actually sees: a skipped photo.

    Interleaving the two panels must not make either skip. Under the shared
    cursor the second device continued where the first left off.
    """
    server = _load_server()
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        _seed_image(plugin.data_dir, name)

    first_kitchen = _sequential(server, plugin, preview=False, device="kitchen")
    for _ in range(2):
        _sequential(server, plugin, preview=False, device="hallway")
    second_kitchen = _sequential(server, plugin, preview=False, device="kitchen")

    order = sorted(["a.jpg", "b.jpg", "c.jpg"])
    expected = order[(order.index(first_kitchen) + 1) % len(order)]
    assert second_kitchen == expected, (
        "the kitchen panel skipped a photo: the hallway's paints moved its cursor"
    )


def _cursor_files(plugin) -> list[str]:
    return sorted(
        p.name for p in plugin.data_dir.iterdir() if p.name.startswith(".sequential_index")
    )


def test_a_render_with_no_device_keeps_the_shared_cursor(app: Flask) -> None:
    """An unbound or virtual-panel render has no device to walk for.

    It keeps the folder-scoped file every album written before the
    per-device cursor already uses, and a device render writes a second
    file named after the device rather than touching the shared one.
    """
    server = _load_server()
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        _seed_image(plugin.data_dir, name)

    _sequential(server, plugin, preview=False)
    unbound = _cursor_files(plugin)
    assert len(unbound) == 1, f"expected one cursor file, got {unbound}"

    _sequential(server, plugin, preview=False, device="kitchen")
    with_device = _cursor_files(plugin)
    assert with_device == [unbound[0], f"{unbound[0]}_kitchen"], (
        "a device render writes its own, readable cursor beside the shared one"
    )
    assert (plugin.data_dir / unbound[0]).read_text(encoding="utf-8") == "0", (
        "the device render must not move the shared cursor"
    )


def test_a_devices_first_render_continues_from_the_shared_cursor(app: Flask) -> None:
    """Binding is the delivery model, so after the upgrade every real push
    arrives with a device id and opens a fresh per-device file. It seeds
    from the shared cursor instead of restarting the album at photo 0."""
    server = _load_server()
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        _seed_image(plugin.data_dir, name)

    before_upgrade = [_sequential(server, plugin, preview=False) for _ in range(2)]
    assert before_upgrade == ["a.jpg", "b.jpg"]

    assert _sequential(server, plugin, preview=False, device="kitchen") == "c.jpg"
    assert _sequential(server, plugin, preview=False, device="hallway") == "c.jpg", (
        "each device seeds from the shared position, not from another device"
    )
    assert _sequential(server, plugin, preview=False, device="kitchen") == "a.jpg"


def test_a_device_id_never_reaches_the_filename_raw(app: Flask) -> None:
    """A registry id (``DEVICE_ID_RE``) is used as-is so the file names its
    panel. Anything else is hashed: a separator or a traversal segment in a
    device id must not be able to steer the write out of the widget's data
    dir."""
    server = _load_server()
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    _seed_image(plugin.data_dir, "a.jpg")

    _sequential(server, plugin, preview=False, device="../../etc/passwd")
    _sequential(server, plugin, preview=False, device="Kitchen Panel")

    written = [p for p in plugin.data_dir.iterdir() if p.name.startswith(".sequential_index_")]
    assert len(written) == 2, "each render wrote its own cursor"
    for path in written:
        assert ".." not in path.name
        assert "/" not in path.name
        assert " " not in path.name
        assert "passwd" not in path.name and "Kitchen" not in path.name
        assert path.parent == plugin.data_dir


def test_fetch_asks_for_the_cell_size(app: Flask) -> None:
    server = _load_server()
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    _seed_image(plugin.data_dir, "cat.jpg")
    ctx = {"data_dir": str(plugin.data_dir), "cell_w": 800, "cell_h": 480}
    out = server.fetch({"folder": ""}, {}, ctx=ctx)
    assert out["url"].endswith("/cat.jpg?w=800&h=480")


def _get_image(client: FlaskClient, url: str) -> tuple[bytes, str]:
    resp = client.get(url)
    try:
        assert resp.status_code == 200
        return resp.get_data(), resp.headers["Content-Type"]
    finally:
        resp.close()


def test_a_big_photo_is_sized_to_cover_the_cell(app: Flask, client: FlaskClient) -> None:
    with client.session_transaction() as sess:
        sess["authed"] = True
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    _seed_image(plugin.data_dir / "x", "big.jpg", size=(4000, 3000))
    data, ctype = _get_image(client, "/plugins/picture_gallery/folders/x/big.jpg?w=800&h=480")
    assert ctype == "image/jpeg"
    assert Image.open(io.BytesIO(data)).size == (800, 600)
    # The sized copy is cached and served again.
    again, _ = _get_image(client, "/plugins/picture_gallery/folders/x/big.jpg?w=800&h=480")
    assert again == data
    # Without a size the original comes back.
    original, _ = _get_image(client, "/plugins/picture_gallery/folders/x/big.jpg")
    assert Image.open(io.BytesIO(original)).size == (4000, 3000)


def test_an_image_the_cells_size_is_served_untouched(app: Flask, client: FlaskClient) -> None:
    with client.session_transaction() as sess:
        sess["authed"] = True
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    folder = plugin.data_dir / "x"
    folder.mkdir(parents=True, exist_ok=True)
    # Pre-dithered artwork for an 800 x 480 panel: exact pixels must survive.
    Image.new("P", (800, 480)).save(folder / "art.png", format="PNG")
    raw = (folder / "art.png").read_bytes()
    data, _ = _get_image(client, "/plugins/picture_gallery/folders/x/art.png?w=800&h=480")
    assert data == raw
    # A smaller image is never enlarged either.
    _seed_image(folder, "small.jpg", size=(400, 300))
    small = (folder / "small.jpg").read_bytes()
    data, _ = _get_image(client, "/plugins/picture_gallery/folders/x/small.jpg?w=800&h=480")
    assert data == small


def test_manifest_lets_lineups_draw_another_image() -> None:
    import json

    manifest = json.loads((Path(__file__).resolve().parents[1] / "plugin.json").read_text())
    assert manifest["lineups"] == {"draw": True}


def _shape_fetch(server, plugin, orientation: str, **ctx) -> str:
    out = server.fetch(
        {"folder": "", "orientation": orientation},
        {},
        ctx={"data_dir": str(plugin.data_dir), **ctx},
    )
    return out["filename"]


def _seed_shapes(plugin) -> None:
    _seed_image(plugin.data_dir, "wide.jpg", size=(90, 60))
    _seed_image(plugin.data_dir, "tall.jpg", size=(60, 90))


MIXED = {"frame_shapes": ["landscape", "portrait"]}


def test_auto_matches_each_frame_when_the_page_is_on_both_shapes(app: Flask) -> None:
    server = _load_server()
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    _seed_shapes(plugin)
    for _ in range(6):
        assert _shape_fetch(server, plugin, "auto", cell_w=800, cell_h=480, **MIXED) == "wide.jpg"
        assert _shape_fetch(server, plugin, "auto", cell_w=480, cell_h=800, **MIXED) == "tall.jpg"


def test_auto_shows_any_picture_on_frames_of_one_shape(app: Flask) -> None:
    server = _load_server()
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    _seed_shapes(plugin)
    seen = {
        _shape_fetch(server, plugin, "auto", cell_w=800, cell_h=480, frame_shapes=["landscape"])
        for _ in range(40)
    }
    assert seen == {"wide.jpg", "tall.jpg"}


def test_match_the_frame_always_filters_and_keeps_squares(app: Flask) -> None:
    server = _load_server()
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    _seed_shapes(plugin)
    _seed_image(plugin.data_dir, "square.jpg", size=(70, 70))
    seen = {_shape_fetch(server, plugin, "frame", cell_w=480, cell_h=800) for _ in range(40)}
    assert seen == {"tall.jpg", "square.jpg"}


def test_a_folder_without_the_frames_shape_shows_any_picture(app: Flask) -> None:
    server = _load_server()
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    _seed_image(plugin.data_dir, "wide.jpg", size=(90, 60))
    assert _shape_fetch(server, plugin, "frame", cell_w=480, cell_h=800) == "wide.jpg"


def test_orientation_reads_exif_without_decoding_photo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Listing a photo folder must not allocate every photo's pixel buffer."""
    from PIL import JpegImagePlugin

    server = _load_server()
    source = tmp_path / "rotated.jpg"
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (120, 80)).save(source, exif=exif)

    def no_decode(self: Any, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("orientation lookup decoded photo pixels")

    monkeypatch.setattr(JpegImagePlugin.JpegImageFile, "load", no_decode)
    assert server._orientation_of(source) == (80, 120, "portrait")


def test_thumbnails_decode_at_reduced_resolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PIL import JpegImagePlugin

    server = _load_server()
    source = tmp_path / "large.jpg"
    Image.new("RGB", (4000, 3000), "red").save(source)
    loaded_sizes: list[tuple[int, int]] = []
    original_load = JpegImagePlugin.JpegImageFile.load

    def record_load(self: Any, *args: Any, **kwargs: Any) -> Any:
        loaded_sizes.append(self.size)
        return original_load(self, *args, **kwargs)

    monkeypatch.setattr(JpegImagePlugin.JpegImageFile, "load", record_load)
    dest = tmp_path / "thumb.jpg"
    assert server._ensure_thumbnail(source, dest) == dest
    assert loaded_sizes and max(w * h for w, h in loaded_sizes) <= 1000 * 750
    with Image.open(dest) as result:
        assert result.size == (320, 240)
        pixel = result.getpixel((160, 120))
        assert isinstance(pixel, tuple) and pixel[0] > 240


def test_cell_copy_decodes_at_reduced_resolution_and_keeps_exif_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PIL import JpegImagePlugin

    server = _load_server()
    source = tmp_path / "large.jpg"
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (4000, 3000), "red").save(source, exif=exif)
    loaded_sizes: list[tuple[int, int]] = []
    original_load = JpegImagePlugin.JpegImageFile.load

    def record_load(self: Any, *args: Any, **kwargs: Any) -> Any:
        loaded_sizes.append(self.size)
        return original_load(self, *args, **kwargs)

    monkeypatch.setattr(JpegImagePlugin.JpegImageFile, "load", record_load)
    dest = server._ensure_sized(source, tmp_path / "sized", (600, 800))
    assert dest is not None
    assert loaded_sizes and max(w * h for w, h in loaded_sizes) <= 1000 * 750
    with Image.open(dest) as result:
        assert result.size == (600, 800)
        assert result.getexif().get(274, 1) == 1


@pytest.mark.parametrize("orientation", range(1, 9))
def test_reduced_photo_copy_preserves_rotated_and_mirrored_content(
    tmp_path: Path, orientation: int
) -> None:
    server = _load_server()
    source = tmp_path / "pattern.jpg"
    exif = Image.Exif()
    exif[274] = orientation
    with Image.new("RGB", (4000, 3000), "red") as image:
        image.paste("blue", (2000, 0, 4000, 3000))
        image.save(source, exif=exif)
    target = (600, 800) if orientation in (5, 6, 7, 8) else (800, 600)
    dest = server._ensure_sized(source, tmp_path / "sized", target)
    assert dest is not None
    with Image.open(source) as image:
        expected = ImageOps.exif_transpose(image).resize(target)
    with Image.open(dest) as result:
        assert result.size == target
        for point in ((100, 100), (target[0] - 100, target[1] - 100)):
            actual, wanted = result.getpixel(point), expected.getpixel(point)
            assert isinstance(actual, tuple) and isinstance(wanted, tuple)
            assert max(abs(a - b) for a, b in zip(actual, wanted, strict=True)) < 10


def _seed_heic(folder_path: Path, name: str, size: tuple[int, int] = (120, 80)) -> Path:
    import app.image_upload  # noqa: F401  (registers Pillow's HEIF opener)

    folder_path.mkdir(parents=True, exist_ok=True)
    out = folder_path / name
    Image.new("RGB", size, (20, 140, 220)).save(out, format="HEIF")
    return out


def test_a_heic_photo_is_listed_and_served_as_a_jpeg(app: Flask, client: FlaskClient) -> None:
    """An iPhone's photos in a linked folder were skipped by the extension
    filter (#754). No browser draws HEIC, the renderer's included, so every
    copy served is a JPEG made from the file, which is left as it is."""
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    server = _load_server()
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    source = _seed_heic(plugin.data_dir / "phone", "IMG_0001.HEIC")
    before = source.read_bytes()

    out = server.fetch({"folder": "phone"}, {}, ctx={"data_dir": str(plugin.data_dir)})
    assert out["filename"] == "IMG_0001.HEIC" and out["count"] == 1

    # Asked for with no size, at a cell smaller than it, and at one larger:
    # a JPEG each time, never the file itself.
    for query, size in (("", (120, 80)), ("?w=60&h=40", (60, 40)), ("?w=600&h=400", (120, 80))):
        data, ctype = _get_image(
            client, f"/plugins/picture_gallery/folders/phone/IMG_0001.HEIC{query}"
        )
        assert ctype == "image/jpeg", query
        with Image.open(io.BytesIO(data)) as img:
            assert img.format == "JPEG", query
            assert img.size == size, query
    _, thumb_type = _get_image(client, "/plugins/picture_gallery/folders/phone/IMG_0001.HEIC/thumb")
    assert thumb_type == "image/jpeg"
    assert source.read_bytes() == before


def test_a_portrait_heic_counts_as_portrait(app: Flask) -> None:
    server = _load_server()
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    _seed_heic(plugin.data_dir / "phone", "tall.heif", size=(60, 120))
    _seed_image(plugin.data_dir / "phone", "wide.jpg", size=(120, 60))
    out = server.fetch(
        {"folder": "phone", "orientation": "portrait"}, {}, ctx={"data_dir": str(plugin.data_dir)}
    )
    assert out["filename"] == "tall.heif" and out["count"] == 1


def test_each_cell_size_and_each_version_of_a_photo_has_its_own_copy(
    app: Flask, client: FlaskClient
) -> None:
    """The sized copy's name lost its size and date at the dot in the image's
    own name, so the first cell to ask set the copy every other cell was
    given, and a photo replaced under the same name kept its old copy."""
    with client.session_transaction() as sess:
        sess["authed"] = True
    plugin = app.config["PLUGIN_REGISTRY"].get("picture_gallery")
    source = _seed_image(plugin.data_dir / "x", "big.jpg", size=(4000, 3000))
    small, _ = _get_image(client, "/plugins/picture_gallery/folders/x/big.jpg?w=400&h=300")
    large, _ = _get_image(client, "/plugins/picture_gallery/folders/x/big.jpg?w=800&h=600")
    assert Image.open(io.BytesIO(small)).size == (400, 300)
    assert Image.open(io.BytesIO(large)).size == (800, 600)

    Image.new("RGB", (2000, 3000), (0, 0, 0)).save(source, format="JPEG")
    os.utime(source, (source.stat().st_atime, source.stat().st_mtime + 10))
    replaced, _ = _get_image(client, "/plugins/picture_gallery/folders/x/big.jpg?w=400&h=300")
    assert Image.open(io.BytesIO(replaced)).size == (400, 600)


@pytest.mark.parametrize(
    ("size", "cell", "layout"),
    [((40, 80), (800, 480), "row"), ((80, 40), (480, 800), "column")],
)
def test_split_pairs_opposite_photos_in_the_cell(app, size, cell, layout):
    server = _load_server()
    data = app.config["PLUGIN_REGISTRY"].get("picture_gallery").data_dir
    for name, dims in (("a.jpg", size), ("b.jpg", size[::-1]), ("c #3.jpg", size)):
        _seed_image(data / "mix", name, dims)
    opts = {"folder": "mix", "mode": "sequential", "orientation": "splitview"}
    ctx = {
        "data_dir": data,
        "cell_w": cell[0],
        "cell_h": cell[1],
        "panel_w": cell[1],
        "panel_h": cell[0],
    }
    result = server.fetch(opts, {}, ctx=ctx)
    assert result["filename"] == "a.jpg"
    assert result["pair_layout"] == layout
    assert result["pair_filename"] == "c #3.jpg"
    assert result["pair_mate_full_url"].endswith(f"/mix/c%20%233.jpg?w={cell[0]}&h={cell[1]}")
    w, h = (399, 480) if layout == "row" else (480, 399)
    assert result["pair_primary_url"].endswith(f"/mix/a.jpg?w={w}&h={h}")
    assert result["pair_mate_url"].endswith(f"/mix/c%20%233.jpg?w={w}&h={h}")
    assert result["url"].endswith(f"/mix/a.jpg?w={cell[0]}&h={cell[1]}")
    assert result["count"] == 3
    assert "pair_mate_url" not in server.fetch(opts, {}, ctx=ctx)
    wrapped = server.fetch(opts, {}, ctx=ctx)
    assert wrapped["filename"] == "c #3.jpg" and wrapped["pair_filename"] == "a.jpg"


@pytest.mark.parametrize(
    ("width", "gap", "pane"),
    [(801, 0, 401), (801, 20, 391), (120, 100, 30), (800, 200, 350), (800, "bad", 400)],
)
def test_split_sizes_the_image_to_each_pane(app, width, gap, pane):
    server = _load_server()
    data = app.config["PLUGIN_REGISTRY"].get("picture_gallery").data_dir
    _seed_image(data, "a.jpg", (40, 80))
    _seed_image(data, "b.jpg", (40, 80))
    result = server.fetch(
        {"mode": "sequential", "orientation": "splitview", "pair_gap": gap},
        {},
        ctx={"data_dir": data, "cell_w": width, "cell_h": 100, "preview": True},
    )
    for key in ("pair_primary_url", "pair_mate_url"):
        assert result[key].endswith(f"?w={pane}&h=100")


def test_split_center_preserves_native_pixels(app):
    server = _load_server()
    data = app.config["PLUGIN_REGISTRY"].get("picture_gallery").data_dir
    for name in ("a.jpg", "b.jpg"):
        _seed_image(data, name, (600, 900))
    result = server.fetch(
        {"mode": "sequential", "orientation": "splitview", "scale": "center"},
        {},
        ctx={"data_dir": data, "cell_w": 800, "cell_h": 480, "preview": True},
    )
    assert result["pair_primary_url"] == result["url"]
    assert result["pair_mate_url"] == result["pair_mate_full_url"]
    assert all("?" not in result[key] for key in ("pair_primary_url", "pair_mate_url"))


@pytest.mark.parametrize(
    ("first", "second", "cell"),
    [
        ((40, 80), (80, 40), (800, 480)),
        ((40, 80), (40, 80), (480, 480)),
        ((40, 80), (40, 80), (480, 800)),
        ((40, 40), (40, 40), (800, 480)),
        ((40, 80), (40, 80), (0, 0)),
        ((40, 80), (40, 80), ("bad", 480)),
    ],
)
def test_split_single_fallback(app, first, second, cell):
    server = _load_server()
    data = app.config["PLUGIN_REGISTRY"].get("picture_gallery").data_dir
    _seed_image(data, "a.jpg", first)
    _seed_image(data, "b.jpg", second)
    result = server.fetch(
        {"mode": "sequential", "orientation": "splitview"},
        {},
        ctx={"data_dir": data, "cell_w": cell[0], "cell_h": cell[1]},
    )
    assert result["filename"] == "a.jpg" and "pair_mate_url" not in result


def test_split_rotation_preview_pin_and_device_cursors(app):
    folder_names = ("a.jpg", "b.jpg", "c.jpg", "d #4.jpg")
    server = _load_server()
    data = app.config["PLUGIN_REGISTRY"].get("picture_gallery").data_dir
    for name in folder_names:
        _seed_image(data, name, (40, 80))
    opts = {"mode": "sequential", "orientation": "splitview"}
    ctx = {"data_dir": data, "panel_w": 800, "panel_h": 480, "target_device_id": "frame1"}
    preview = server.fetch(opts, {}, ctx={**ctx, "preview": True})
    assert preview["pair_filename"] == "b.jpg"
    assert not list(data.glob(".sequential_index*"))
    assert server.fetch(opts, {}, ctx=ctx) == preview
    pin = server.fetch({**opts, "file": "c.jpg"}, {}, ctx=ctx)
    assert pin["filename"] == "c.jpg" and "pair_mate_url" not in pin
    encoded = server.fetch({**opts, "file": "d #4.jpg"}, {}, ctx=ctx)
    assert encoded["url"].endswith("d%20%234.jpg") and "pair_mate_url" not in encoded
    missing = server.fetch({**opts, "file": "removed.jpg"}, {}, ctx=ctx)
    assert missing["url"] is None and "pinned photo" in missing["error"]
    assert "pair_mate_url" not in missing
    assert server.fetch(opts, {}, ctx=ctx)["filename"] == "b.jpg"
    assert server.fetch(opts, {}, ctx={**ctx, "target_device_id": "frame2"}) == preview
    assert server.fetch({"mode": "sequential"}, {}, ctx=ctx)["filename"] == "a.jpg"


def test_split_random_exif_and_missing_mate(app, monkeypatch):
    server = _load_server()
    data = app.config["PLUGIN_REGISTRY"].get("picture_gallery").data_dir
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (80, 40)).save(data / "a.jpg", exif=exif)
    (data / "b.jpg").write_bytes(b"invalid")
    _seed_image(data / "other", "away.jpg", (40, 80))
    monkeypatch.setattr(server.random, "choice", lambda images: images[0])
    ctx = {"data_dir": data, "cell_w": 800, "cell_h": 480}
    opts = {"orientation": "splitview"}
    assert "pair_mate_url" not in server.fetch(opts, {}, ctx=ctx)
    _seed_image(data, "c.jpg", (40, 80))
    result = server.fetch(opts, {}, ctx=ctx)
    assert result["filename"] == "a.jpg" and result["pair_filename"] == "c.jpg"
    assert "pair_mate_url" not in server.fetch({}, {}, ctx=ctx)


def test_split_skips_an_oversized_partner(app, monkeypatch):
    server = _load_server()
    data = app.config["PLUGIN_REGISTRY"].get("picture_gallery").data_dir
    _seed_image(data, "a.jpg", (40, 80))
    _seed_image(data, "b.jpg", (120, 240))
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 4000)
    options = {"orientation": "splitview", "mode": "sequential"}
    ctx = {"data_dir": data, "cell_w": 800, "cell_h": 480, "preview": True}
    first = server.fetch(options, {}, ctx=ctx)
    assert first["filename"] == "a.jpg" and "pair_mate_url" not in first
    _seed_image(data, "c.jpg", (40, 80))
    assert server.fetch(options, {}, ctx=ctx)["pair_filename"] == "c.jpg"


def test_split_distinct_partner_cache_keys(app, client):
    server = _load_server()
    with client.session_transaction() as session:
        session["authed"] = True
    data = app.config["PLUGIN_REGISTRY"].get("picture_gallery").data_dir
    for name, colour in (("a b.jpg", "red"), ("a_b.jpg", "blue")):
        Image.new("RGB", (400, 800), colour).save(data / name)
        os.utime(data / name, (12345678, 12345678))
    # Seed the ambiguous old cache entry with the first pane's red pixels.
    source = data / "a b.jpg"
    old = server._thumb_path(data, server.ROOT_FOLDER_VALUE, source.name, source).stem
    legacy = data / server.SIZED_DIR / (old + "__100x120")
    assert server._ensure_sized(source, legacy, (100, 120)) is not None
    opts = {"mode": "sequential", "orientation": "splitview", "pair_gap": 0}
    ctx = {"data_dir": data, "cell_w": 200, "cell_h": 120}
    pair = server.fetch(opts, {}, ctx=ctx)
    for key, channel in (("pair_primary_url", 0), ("pair_mate_url", 2)):
        content, _ = _get_image(client, pair[key])
        with Image.open(io.BytesIO(content)) as photo:
            assert photo.size == (100, 200)
            assert photo.getpixel((5, 5))[channel] > 230

    # An external album sync can preserve both file size and mtime.
    for key, name in (("pair_primary_url", "a b.jpg"), ("pair_mate_url", "a_b.jpg")):
        old_file = data / name
        replacement = data / "replacement.jpg"
        Image.new("RGB", (400, 800), "lime").save(replacement)
        assert old_file.stat().st_size == replacement.stat().st_size
        os.utime(replacement, (12345678, 12345678))
        replacement.replace(old_file)
        content, _ = _get_image(client, pair[key])
        with Image.open(io.BytesIO(content)) as photo:
            assert photo.getpixel((5, 5))[1] > 230


@pytest.mark.skipif(os.name != "posix", reason="POSIX filenames can contain arbitrary bytes")
def test_split_skips_unaddressable_filenames(app):
    server = _load_server()
    data = app.config["PLUGIN_REGISTRY"].get("picture_gallery").data_dir
    bad = os.fsdecode(b"a-\xff.jpg")
    # POSIX also includes macOS filesystems that reject non-UTF-8 names.
    try:
        (data / bad).touch()
    except OSError as exc:
        if exc.errno not in (errno.EILSEQ, errno.EINVAL, errno.EPERM):
            raise
        pytest.skip("This filesystem rejects the invalid byte in the fixture")
    for name in (bad, "b.jpg", "c.jpg"):
        _seed_image(data, name, (40, 80))
    ctx = {"data_dir": data, "cell_w": 800, "cell_h": 480, "preview": True}
    opts = {"orientation": "splitview", "mode": "sequential"}
    pair = server.fetch(opts, {}, ctx=ctx)
    assert (pair["filename"], pair["pair_filename"]) == ("b.jpg", "c.jpg")
    for orientation in ("any", "splitview"):
        with app.app_context():
            shown = server.shown_files(
                "", [bad, "b.jpg", "c.jpg"], {"orientation": orientation}, ctx
            )
        assert shown == ["b.jpg", "c.jpg"]
        pin = {**opts, "orientation": orientation, "file": bad}
        assert server.fetch(pin, {}, ctx={**ctx, "preview": False})["url"] is None
    assert not list(data.glob(".sequential_index*"))


def test_split_rechecks_an_album_update_with_preserved_mtime(app):
    server = _load_server()
    data = app.config["PLUGIN_REGISTRY"].get("picture_gallery").data_dir
    _seed_image(data, "a.jpg", (40, 80))
    second = _seed_image(data, "b.jpg", (40, 80))
    opts = {"mode": "sequential", "orientation": "splitview"}
    ctx = {"data_dir": data, "cell_w": 800, "cell_h": 480, "preview": True}
    assert server.fetch(opts, {}, ctx=ctx)["pair_filename"] == "b.jpg"
    timestamp = second.stat().st_mtime_ns
    new = _seed_image(data, "replacement.jpg", (80, 40))
    os.utime(new, ns=(timestamp, timestamp))
    new.replace(second)
    assert "pair_mate_url" not in server.fetch(opts, {}, ctx=ctx)
    _seed_image(data, "c.jpg", (40, 80))
    assert server.fetch(opts, {}, ctx=ctx)["pair_filename"] == "c.jpg"
