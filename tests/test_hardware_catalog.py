"""Hardware catalog: discover, schema validation, derived-kind registration."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app import device_loader, hardware_catalog
from app.main import REPO_ROOT


@pytest.fixture
def hardware_schema_path() -> Path:
    return REPO_ROOT / "schema" / "hardware.schema.json"


@pytest.fixture
def device_schema_path() -> Path:
    return REPO_ROOT / "schema" / "device.schema.json"


def _write_protocol(devices_dir: Path, name: str, *, panel: dict[str, Any] | None = None) -> Path:
    """Drop a minimal protocol-level device folder under ``devices_dir``."""
    d = devices_dir / name
    d.mkdir(parents=True)
    manifest = {
        "tesserae_compat": "1.x",
        "name": f"{name} protocol",
        "version": "0.0.1",
        "renderers": ["pi_png"],
        "status_topic": f"tesserae/{name}/status",
        "panel": panel or {"w": 800, "h": 480, "orientation": "landscape"},
    }
    (d / "device.json").write_text(json.dumps(manifest))
    (d / "device.py").write_text("def parse_status(payload):\n    return {}\n")
    return d


def _write_hardware(
    hardware_dir: Path,
    *,
    vendor: str,
    file_name: str,
    manifest: dict[str, Any],
) -> Path:
    vendor_dir = hardware_dir / vendor
    vendor_dir.mkdir(parents=True, exist_ok=True)
    path = vendor_dir / file_name
    path.write_text(json.dumps(manifest))
    return path


def _hardware_manifest(
    *,
    sku_id: str = "test_sku",
    protocol: str = "test_protocol",
    panel_w: int = 1200,
    panel_h: int = 1600,
    **extra: Any,
) -> dict[str, Any]:
    base: dict[str, Any] = {
        "tesserae_compat": "1.x",
        "id": sku_id,
        "name": "Test SKU",
        "vendor": "Test Vendor",
        "protocol": protocol,
        "panel": {"w": panel_w, "h": panel_h, "orientation": "landscape"},
    }
    base.update(extra)
    return base


def test_bundled_hardware_loads_against_real_protocols(
    tmp_path: Path, device_schema_path: Path, hardware_schema_path: Path
) -> None:
    """The repo's bundled hardware/ entries load cleanly against the
    bundled protocol-level devices/, with no schema or wiring errors."""
    registry = device_loader.discover(
        REPO_ROOT / "devices",
        schema_path=device_schema_path,
        data_root=tmp_path,
        hardware_dir=REPO_ROOT / "hardware",
        hardware_schema_path=hardware_schema_path,
    )
    assert registry.errors == []
    assert "seeed_reterminal_e1003" in registry.devices
    sku = registry.devices["seeed_reterminal_e1003"]
    assert sku.panel is not None
    # Landscape-native as of v0.64.57 (the unified firmware's IT8951 driver
    # writes in landscape order); the manifest used to declare portrait dims
    # while it routed through TRMNL BYOS + trmnl_png.
    assert sku.panel["w"] == 1872
    assert sku.panel["h"] == 1404
    assert sku.manifest["vendor"] == "Seeed Studio"


def test_ee02_kits_share_frames_but_have_distinct_ota_kinds(
    tmp_path: Path, device_schema_path: Path, hardware_schema_path: Path
) -> None:
    registry = device_loader.discover(
        REPO_ROOT / "devices",
        schema_path=device_schema_path,
        data_root=tmp_path,
        hardware_dir=REPO_ROOT / "hardware",
        hardware_schema_path=hardware_schema_path,
    )
    kit = registry.devices["seeed_ee02_709"]
    large = registry.devices["seeed_ee02"]
    assert kit.id != large.id
    assert kit.kind_of is None and large.kind_of is None
    assert "7.09" in kit.display_name and "13.3" in large.display_name
    assert kit.manifest["protocol_config"]["model_header"] == "Seeed_EE02_709"
    assert kit.manifest["_catalog_entry"]["protocol"] == "esp32_client"
    assert kit.renderer_ids == large.renderer_ids == ["esp32_bin"]
    assert kit.panel is not None
    assert (kit.panel["w"], kit.panel["h"]) == (1200, 1600)
    assert (kit.panel["native_w"], kit.panel["native_h"]) == (1200, 1600)
    assert kit.panel["orientation"] == "portrait"
    assert kit.panel["gamut"] == "spectra_6"


def test_xiao_75_c3_panel_is_its_own_kind_sharing_the_mono_wire_contract(
    tmp_path: Path, device_schema_path: Path, hardware_schema_path: Path
) -> None:
    """Seeed's integrated XIAO 7.5" ePaper Panel (ESP32-C3 on board) is a
    different product from the XIAO ePaper 7.5" (S3) DIY kit around the
    same glass. It packs the identical 1-bpp frame, so it inherits
    esp32_bw_client + esp32_bw_bin unchanged; it needs its own kind
    because the kind id names the OTA lineage and the two firmware
    images are not interchangeable.

    Also pins the display names apart. A tester who picked the S3 kit
    from the kind list for a C3 panel is what sent this SKU down the
    wrong path in the first place, so "they read differently in the
    picker" is the behaviour under test, not incidental copy."""
    registry = device_loader.discover(
        REPO_ROOT / "devices",
        schema_path=device_schema_path,
        data_root=tmp_path,
        hardware_dir=REPO_ROOT / "hardware",
        hardware_schema_path=hardware_schema_path,
    )
    assert registry.errors == []

    c3 = registry.devices["xiao_epaper_panel_75_c3"]
    s3 = registry.devices["xiao_epaper_75"]

    # Distinct kinds, not an alias: the C3 must not resolve to the S3 kit.
    assert c3.id != s3.id
    assert c3.kind_of is None and s3.kind_of is None

    # Same wire contract: same protocol, same renderers (mono default, grey
    # selectable once the firmware advertises it), same 48000-byte mono frame.
    assert c3.manifest["_catalog_entry"]["protocol"] == "esp32_bw_client"
    assert c3.manifest["renderers"] == s3.manifest["renderers"]
    assert c3.manifest["renderers"] == ["esp32_bw_bin", "esp32_gray2_bin"]
    assert c3.panel is not None
    assert (c3.panel["w"], c3.panel["h"]) == (800, 480)
    assert c3.panel["gamut"] == "mono"
    assert c3.panel["w"] * c3.panel["h"] // 8 == 48000

    # Names have to be tellable apart at a glance in the kind picker.
    # Three entries share this glass: the C3 panel on Tesserae firmware,
    # the same C3 panel on TRMNL BYOS, and the S3 DIY kit.
    names = {d.display_name for d in (c3, s3, registry.devices["seeed_xiao_75"])}
    assert len(names) == 3, f"XIAO 7.5 kinds must not share a display name: {names}"
    assert "(C3)" in c3.display_name
    assert "S3" in s3.display_name


def test_ee03_is_its_own_kind_sharing_the_e1003_gray_wire_contract(
    tmp_path: Path, device_schema_path: Path, hardware_schema_path: Path
) -> None:
    """The XIAO ePaper EE03 puts the reTerminal E1003's exact panel +
    controller combo (ED103TC2 behind an IT8951) on the XIAO driver board,
    so it packs the identical 4-bpp grayscale frame via esp32_gray_bin. It
    still needs its own kind because the kind id names the OTA lineage and
    the two firmware images are not interchangeable, and it must carry
    auto_select: false so relay pairing never infers it over the E1003
    (identical protocol, gamut, and geometry on the wire)."""
    registry = device_loader.discover(
        REPO_ROOT / "devices",
        schema_path=device_schema_path,
        data_root=tmp_path,
        hardware_dir=REPO_ROOT / "hardware",
        hardware_schema_path=hardware_schema_path,
    )
    assert registry.errors == []

    ee03 = registry.devices["seeed_ee03"]
    e1003 = registry.devices["seeed_reterminal_e1003"]

    # Distinct kinds, not an alias.
    assert ee03.id != e1003.id
    assert ee03.kind_of is None and e1003.kind_of is None

    # Same wire contract: same protocol, renderer, geometry, gamut, bytes.
    assert ee03.manifest["_catalog_entry"]["protocol"] == "esp32_client"
    assert ee03.manifest["renderers"] == e1003.manifest["renderers"] == ["esp32_gray_bin"]
    assert ee03.panel is not None
    assert (ee03.panel["w"], ee03.panel["h"]) == (1872, 1404)
    assert ee03.panel["gamut"] == "gray_16"
    assert ee03.panel["w"] * ee03.panel["h"] // 2 == 1314144

    # Indistinguishable on the wire -> inference must stay off.
    assert ee03.manifest["_catalog_entry"]["auto_select"] is False

    # The EE03 has no touch overlay; the E1003 does.
    assert ee03.manifest.get("touch") is not True
    assert e1003.manifest.get("touch") is True


def test_lilygo_t5s3_pro_is_its_own_kind_sharing_the_papers3_wire_contract(
    tmp_path: Path, device_schema_path: Path, hardware_schema_path: Path
) -> None:
    """The T5 E-Paper S3 Pro / Pro Lite drives the PaperS3's ED047TC1 glass,
    so it packs the identical 4-bpp grayscale frame via esp32_gray_bin and is
    used landscape (the composition is the glass's own 960x540). It still
    needs its own kind because the kind id names the OTA lineage and the
    firmware images are not interchangeable, and it must carry
    auto_select: false so relay pairing never infers it over the PaperS3
    (identical protocol, gamut, and byte count on the wire)."""
    registry = device_loader.discover(
        REPO_ROOT / "devices",
        schema_path=device_schema_path,
        data_root=tmp_path,
        hardware_dir=REPO_ROOT / "hardware",
        hardware_schema_path=hardware_schema_path,
    )
    assert registry.errors == []

    t5 = registry.devices["lilygo_t5s3_pro"]
    papers3 = registry.devices["m5stack_papers3"]

    # Distinct kinds, not an alias.
    assert t5.id != papers3.id
    assert t5.kind_of is None and papers3.kind_of is None

    # Same wire contract: protocol, renderer, gamut and bytes per frame.
    assert t5.manifest["_catalog_entry"]["protocol"] == "esp32_client"
    assert t5.manifest["renderers"] == papers3.manifest["renderers"] == ["esp32_gray_bin"]
    assert t5.panel is not None
    assert (t5.panel["w"], t5.panel["h"]) == (960, 540)
    assert t5.panel["orientation"] == "landscape"
    assert t5.panel["gamut"] == "gray_16"
    assert t5.panel["w"] * t5.panel["h"] // 2 == 259200

    # Indistinguishable on the wire -> inference must stay off.
    assert t5.manifest["_catalog_entry"]["auto_select"] is False

    # The firmware does not wire up the GT911 touch panel.
    assert t5.manifest.get("touch") is not True


def test_lilygo_t5s3_epd47_is_its_own_kind_sharing_the_papers3_wire_contract(
    tmp_path: Path, device_schema_path: Path, hardware_schema_path: Path
) -> None:
    """The T5 4.7" E-Paper S3 V2.4 drives the same ED047TC1 glass as the
    PaperS3 and the T5 S3 Pro and packs the identical 4-bpp frame, used
    landscape. Its panel control sits behind a 74HCT4094, not the Pro's
    TPS65185, so the firmware images differ and it is its own kind (the kind
    names the OTA lineage), never inferred from a relay self-report."""
    registry = device_loader.discover(
        REPO_ROOT / "devices",
        schema_path=device_schema_path,
        data_root=tmp_path,
        hardware_dir=REPO_ROOT / "hardware",
        hardware_schema_path=hardware_schema_path,
    )
    assert registry.errors == []

    board = registry.devices["lilygo_t5s3_epd47"]
    pro = registry.devices["lilygo_t5s3_pro"]
    papers3 = registry.devices["m5stack_papers3"]

    assert len({board.id, pro.id, papers3.id}) == 3
    assert board.kind_of is None

    assert board.manifest["_catalog_entry"]["protocol"] == "esp32_client"
    assert board.manifest["renderers"] == papers3.manifest["renderers"] == ["esp32_gray_bin"]
    assert board.panel is not None
    assert (board.panel["w"], board.panel["h"]) == (960, 540)
    assert board.panel["orientation"] == "landscape"
    assert board.panel["gamut"] == "gray_16"
    assert board.panel["w"] * board.panel["h"] // 2 == 259200

    assert board.manifest["_catalog_entry"]["auto_select"] is False
    assert board.manifest.get("touch") is not True


def test_kobo_colour_readers_take_the_kaleido_png_renderer_first(
    tmp_path: Path, hardware_schema_path: Path, device_schema_path: Path
) -> None:
    """The Kobo Libra Colour and Clara Colour are Kaleido 3 panels on the
    KOReader protocol: same pairing and polling as the grey Kobos, but
    the gamut is ``kaleido3`` and the renderer list puts ``kaleido_png``
    first so a device created from the SKU kind gets the colour PNG by
    default, with the grey packers still offered."""
    registry = device_loader.discover(
        REPO_ROOT / "devices",
        schema_path=device_schema_path,
        data_root=tmp_path,
        hardware_dir=REPO_ROOT / "hardware",
        hardware_schema_path=hardware_schema_path,
    )
    assert registry.errors == []
    expected_dims = {"kobo_libra_colour": (1264, 1680), "kobo_clara_colour": (1072, 1448)}
    for kind_id, dims in expected_dims.items():
        kind = registry.devices[kind_id]
        assert kind.kind_of is None
        assert kind.manifest["_catalog_entry"]["protocol"] == "koreader_client"
        assert kind.renderer_ids[0] == "kaleido_png"
        assert "esp32_gray_bin" in kind.renderer_ids
        assert kind.panel is not None
        assert (kind.panel["w"], kind.panel["h"]) == dims
        assert kind.panel["orientation"] == "portrait"
        assert kind.panel["gamut"] == "kaleido3"
        assert kind.manifest["image_format"] == "png"
    # The grey siblings are untouched.
    assert registry.devices["kobo_clara_hd"].renderer_ids[0] == "esp32_gray_bin"


def test_papermono_is_its_own_kind_sharing_the_sticky_wire_contract(
    tmp_path: Path, device_schema_path: Path, hardware_schema_path: Path
) -> None:
    """The M5Stack PaperMono carries the reTerminal Sticky's controller family
    (SSD1677, 800x480 scan mounted portrait) and its firmware transposes on
    the device the same way, so it packs the identical 96000-byte 2-bpp frame
    at the same 120-byte portrait stride via esp32_gray2_bin. It still needs
    its own kind because the kind id names the OTA lineage, and it must carry
    auto_select: false so relay pairing never infers it over the Sticky or
    the Xteink X4 gray build (identical protocol, gamut and geometry on the
    wire, and this id sorts ahead of both)."""
    registry = device_loader.discover(
        REPO_ROOT / "devices",
        schema_path=device_schema_path,
        data_root=tmp_path,
        hardware_dir=REPO_ROOT / "hardware",
        hardware_schema_path=hardware_schema_path,
    )
    assert registry.errors == []

    papermono = registry.devices["m5stack_papermono"]
    sticky = registry.devices["seeed_reterminal_sticky"]

    assert papermono.id != sticky.id
    assert papermono.kind_of is None and sticky.kind_of is None

    # Same wire contract, stride included: native dims are the composition.
    assert papermono.manifest["_catalog_entry"]["protocol"] == "esp32_bw_client"
    assert papermono.manifest["renderers"] == sticky.manifest["renderers"] == ["esp32_gray2_bin"]
    assert papermono.panel is not None
    assert (papermono.panel["w"], papermono.panel["h"]) == (480, 800)
    assert (papermono.panel["native_w"], papermono.panel["native_h"]) == (480, 800)
    assert papermono.panel["gamut"] == "gray_4"
    assert papermono.panel["orientation"] == sticky.panel["orientation"] == "portrait"
    assert papermono.panel["w"] * papermono.panel["h"] // 4 == 96000

    # Indistinguishable on the wire -> inference must stay off. The id sorts
    # ahead of both siblings, so this is what keeps them from being relabelled.
    assert papermono.manifest["_catalog_entry"]["auto_select"] is False
    assert papermono.id < sticky.id and papermono.id < "xteink_x4_gray"

    # Both carry a touch digitiser and expose the same runtime touch knobs.
    assert papermono.manifest.get("touch") is True
    assert sticky.manifest.get("touch") is True
    ext = papermono.manifest["config_schema"]
    assert {"touch_enabled", "touch_linger_s", "frontlight_pct", "beep_enabled"} <= set(ext)
    assert (ext["frontlight_pct"]["min"], ext["frontlight_pct"]["max"]) == (0, 100)

    # Touch wake (#327) is a GT911 mode: the Sticky and the E1003 offer it,
    # the PaperMono's FocalTech controller has no such mode and never sees it.
    sticky_ext = sticky.manifest["config_schema"]
    assert sticky_ext["skip_sd_card"]["default"] is False
    assert sticky.validate_config({"sleep_interval_s": 300, "skip_sd_card": True}) == (True, None)
    assert not sticky.validate_config({"sleep_interval_s": 300, "skip_sd_card": "yes"})[0]
    assert sticky_ext["touch_wake"]["type"] == "select"
    assert sticky_ext["touch_wake"]["default"] == "tap"
    assert [c["value"] for c in sticky_ext["touch_wake"]["choices"]] == ["tap", "gesture", "button"]
    assert sticky.validate_config({"sleep_interval_s": 300, "touch_wake": "button"}) == (True, None)
    assert "touch_wake" not in ext
    e1003 = registry.devices["seeed_reterminal_e1003"]
    assert e1003.manifest["config_schema"]["touch_wake"]["default"] == "tap"
    # The shared validator rejects unknown wake modes.
    assert sticky.validate_config({"sleep_interval_s": 300, "touch_wake": "gesture"}) == (
        True,
        None,
    )
    assert sticky.validate_config({"sleep_interval_s": 300, "touch_wake": "tap"}) == (True, None)
    ok, err = sticky.validate_config({"sleep_interval_s": 300, "touch_wake": "doze"})
    assert ok is False and err is not None and "touch_wake" in err


def test_discover_validates_schema(tmp_path: Path, hardware_schema_path: Path) -> None:
    """A hardware entry missing a required field surfaces as a LoaderError
    with the field path in the message, not a crash."""
    _write_hardware(
        tmp_path,
        vendor="acme",
        file_name="bad.json",
        manifest={"tesserae_compat": "1.x", "id": "bad_sku"},  # missing name, vendor, etc.
    )
    entries, errors = hardware_catalog.discover_hardware(tmp_path, schema_path=hardware_schema_path)
    assert entries == []
    assert len(errors) == 1
    assert "hardware schema" in errors[0].message


def test_unknown_protocol_surfaces_as_error(
    tmp_path: Path, device_schema_path: Path, hardware_schema_path: Path
) -> None:
    """A hardware entry referencing a protocol that doesn't exist in the
    registry surfaces as 'unknown protocol' rather than silently
    skipping."""
    devs = tmp_path / "devices"
    devs.mkdir()
    hw = tmp_path / "hardware"
    _write_hardware(
        hw,
        vendor="acme",
        file_name="orphan.json",
        manifest=_hardware_manifest(sku_id="orphan_sku", protocol="does_not_exist"),
    )
    registry = device_loader.discover(
        devs,
        schema_path=device_schema_path,
        data_root=tmp_path / "data",
        hardware_dir=hw,
        hardware_schema_path=hardware_schema_path,
    )
    assert "orphan_sku" not in registry.devices
    assert any("unknown protocol" in err.message for err in registry.errors)


def test_hardware_entry_derives_from_protocol(
    tmp_path: Path, device_schema_path: Path, hardware_schema_path: Path
) -> None:
    """The derived kind borrows the protocol's parse_status module + status
    topic but carries its own panel, vendor, and protocol_config."""
    devs = tmp_path / "devices"
    _write_protocol(devs, "test_protocol")
    hw = tmp_path / "hardware"
    _write_hardware(
        hw,
        vendor="acme",
        file_name="sku.json",
        manifest=_hardware_manifest(
            sku_id="acme_super",
            protocol="test_protocol",
            panel_w=1200,
            panel_h=1600,
            description="Test SKU description",
            protocol_config={"model_header": "ACME Super", "extra_key": 42},
        ),
    )
    registry = device_loader.discover(
        devs,
        schema_path=device_schema_path,
        data_root=tmp_path / "data",
        hardware_dir=hw,
        hardware_schema_path=hardware_schema_path,
    )
    assert "acme_super" in registry.devices
    sku = registry.devices["acme_super"]
    proto = registry.devices["test_protocol"]
    assert sku.module is proto.module  # shared parse_status
    assert sku.status_topic == proto.status_topic
    assert sku.panel is not None
    assert (sku.panel["w"], sku.panel["h"]) == (1200, 1600)
    assert sku.manifest["vendor"] == "Test Vendor"
    assert sku.manifest["protocol_config"] == {
        "model_header": "ACME Super",
        "extra_key": 42,
    }


def test_folder_wins_on_id_conflict(
    tmp_path: Path, device_schema_path: Path, hardware_schema_path: Path
) -> None:
    """When a hardware entry's id collides with an existing protocol folder,
    the folder wins and the hardware entry surfaces as 'id already in use'
    rather than silently shadowing the folder kind."""
    devs = tmp_path / "devices"
    _write_protocol(devs, "trmnl_client")
    hw = tmp_path / "hardware"
    _write_hardware(
        hw,
        vendor="vendor",
        file_name="collision.json",
        manifest=_hardware_manifest(sku_id="trmnl_client", protocol="trmnl_client"),
    )
    registry = device_loader.discover(
        devs,
        schema_path=device_schema_path,
        data_root=tmp_path / "data",
        hardware_dir=hw,
        hardware_schema_path=hardware_schema_path,
    )
    # Folder-defined kind is still the one in the registry.
    folder_kind = registry.devices["trmnl_client"]
    assert folder_kind.manifest["name"] == "trmnl_client protocol"
    assert any("already in use" in err.message for err in registry.errors)


def test_deprecated_aliases_register_as_lookup_targets(
    tmp_path: Path, device_schema_path: Path, hardware_schema_path: Path
) -> None:
    """A deprecated alias on a hardware entry registers the derived Device
    under both the canonical id and each alias, so device-instance files
    keyed on the old id keep resolving after a rename."""
    devs = tmp_path / "devices"
    _write_protocol(devs, "test_protocol")
    hw = tmp_path / "hardware"
    _write_hardware(
        hw,
        vendor="acme",
        file_name="renamed.json",
        manifest=_hardware_manifest(
            sku_id="new_name",
            protocol="test_protocol",
            deprecated_aliases=["old_name", "older_name"],
        ),
    )
    registry = device_loader.discover(
        devs,
        schema_path=device_schema_path,
        data_root=tmp_path / "data",
        hardware_dir=hw,
        hardware_schema_path=hardware_schema_path,
    )
    assert "new_name" in registry.devices
    assert "old_name" in registry.devices
    assert "older_name" in registry.devices
    # All three resolve to the same Device, so a parse_status call routes
    # through the same protocol module regardless of which id the caller
    # used to look it up.
    assert registry.devices["new_name"] is registry.devices["old_name"]
    assert registry.devices["new_name"] is registry.devices["older_name"]


def test_config_schema_extends_merges_additively(
    tmp_path: Path, device_schema_path: Path, hardware_schema_path: Path
) -> None:
    """``config_schema_extends`` adds fields to the protocol's
    ``config_schema`` without replacing the existing form."""
    devs = tmp_path / "devices"
    proto_dir = _write_protocol(devs, "test_protocol")
    # Re-write the manifest with a config_schema so we can verify the
    # merge keeps the protocol's original fields.
    base_manifest = {
        "tesserae_compat": "1.x",
        "name": "test_protocol",
        "version": "0.0.1",
        "renderers": ["pi_png"],
        "status_topic": "tesserae/test_protocol/status",
        "panel": {"w": 800, "h": 480, "orientation": "landscape"},
        "config_schema": {"refresh_rate_s": {"type": "int", "default": 60, "label": "Refresh"}},
    }
    (proto_dir / "device.json").write_text(json.dumps(base_manifest))

    hw = tmp_path / "hardware"
    _write_hardware(
        hw,
        vendor="acme",
        file_name="extended.json",
        manifest=_hardware_manifest(
            sku_id="extended_sku",
            protocol="test_protocol",
            config_schema_extends={
                "brightness": {"type": "int", "default": 50, "label": "Brightness"}
            },
        ),
    )
    registry = device_loader.discover(
        devs,
        schema_path=device_schema_path,
        data_root=tmp_path / "data",
        hardware_dir=hw,
        hardware_schema_path=hardware_schema_path,
    )
    sku = registry.devices["extended_sku"]
    schema = sku.config_schema
    assert "refresh_rate_s" in schema  # protocol's field preserved
    assert "brightness" in schema  # extension applied
    assert schema["brightness"]["default"] == 50


def test_hardware_renderers_override_replaces_protocol_default(
    tmp_path: Path, device_schema_path: Path, hardware_schema_path: Path
) -> None:
    """When a hardware entry declares its own ``renderers`` array, the
    derived kind picks up that list instead of inheriting the
    protocol's default. Used when the same wire protocol serves panels
    with meaningfully different output formats: TRMNL BYOS drives both
    mono panels (1-bit trmnl_png) and colour panels (indexed-palette
    trmnl_png_color) over the exact same /api/display flow, and only
    the renderer differs per-SKU."""
    devs = tmp_path / "devices"
    # Protocol declares one renderer as its default; the hardware entry
    # will override with something different.
    _write_protocol(devs, "test_protocol")
    hw = tmp_path / "hardware"
    _write_hardware(
        hw,
        vendor="vendor",
        file_name="colour_sku.json",
        manifest=_hardware_manifest(
            sku_id="colour_sku",
            protocol="test_protocol",
            renderers=["esp32_bin"],  # different from the protocol's ["pi_png"]
        ),
    )
    registry = device_loader.discover(
        devs,
        schema_path=device_schema_path,
        data_root=tmp_path / "data",
        hardware_dir=hw,
        hardware_schema_path=hardware_schema_path,
    )
    sku = registry.devices["colour_sku"]
    assert sku.renderer_ids == ["esp32_bin"], (
        "renderers list on the hardware manifest must replace the "
        f"protocol's default; got {sku.renderer_ids!r}"
    )


def test_hardware_without_renderers_inherits_from_protocol(
    tmp_path: Path, device_schema_path: Path, hardware_schema_path: Path
) -> None:
    """A hardware entry that DOESN'T declare renderers still inherits
    the protocol's defaults, so the common case (99% of SKUs) doesn't
    need to duplicate the renderer list."""
    devs = tmp_path / "devices"
    _write_protocol(devs, "test_protocol")
    hw = tmp_path / "hardware"
    _write_hardware(
        hw,
        vendor="vendor",
        file_name="inherit_sku.json",
        manifest=_hardware_manifest(sku_id="inherit_sku", protocol="test_protocol"),
    )
    registry = device_loader.discover(
        devs,
        schema_path=device_schema_path,
        data_root=tmp_path / "data",
        hardware_dir=hw,
        hardware_schema_path=hardware_schema_path,
    )
    sku = registry.devices["inherit_sku"]
    assert sku.renderer_ids == ["pi_png"]  # protocol's default


def test_underscore_prefixed_files_ignored(
    tmp_path: Path, device_schema_path: Path, hardware_schema_path: Path
) -> None:
    """Files starting with ``_`` are treated as notes / drafts and skipped
    by the discovery walk."""
    devs = tmp_path / "devices"
    _write_protocol(devs, "test_protocol")
    hw = tmp_path / "hardware"
    _write_hardware(
        hw,
        vendor="acme",
        file_name="_draft.json",
        manifest=_hardware_manifest(sku_id="should_skip", protocol="test_protocol"),
    )
    registry = device_loader.discover(
        devs,
        schema_path=device_schema_path,
        data_root=tmp_path / "data",
        hardware_dir=hw,
        hardware_schema_path=hardware_schema_path,
    )
    assert "should_skip" not in registry.devices
    assert registry.errors == []


def test_badger_badges_pin_the_frame_shapes_their_app_unpacks(
    tmp_path: Path, device_schema_path: Path, hardware_schema_path: Path
) -> None:
    """The tesserae-device-badger app writes the .bin frame straight into
    each badge's framebuffer, so the wire shape is part of the contract.

    Badger 2040 W: a 296x128 dashboard turned onto a portrait 128x296
    native buffer (4736 bytes of esp32_bw_bin); the app reverses each
    16-byte row into PicoGraphics' column-major 1-bit layout. Declaring
    the native dims landscape would hand it rows it reads as columns.

    Badger 2350: 264x176 four-grey, esp32_gray2_bin, no rotation (11616
    bytes); the app expands it into Badgeware's RGBA screen.

    Both are REST-only clients, so no Switch to MQTT."""
    from app.device_service import transport_switchable

    registry = device_loader.discover(
        REPO_ROOT / "devices",
        schema_path=device_schema_path,
        data_root=tmp_path,
        hardware_dir=REPO_ROOT / "hardware",
        hardware_schema_path=hardware_schema_path,
    )
    w = registry.devices["pimoroni_badger_2040_w"]
    assert w.manifest["renderers"] == ["esp32_bw_bin"]
    assert (w.panel["w"], w.panel["h"]) == (296, 128)
    assert (w.panel["native_w"], w.panel["native_h"]) == (128, 296)
    assert w.panel["gamut"] == "mono"
    assert not transport_switchable(w)

    b = registry.devices["pimoroni_badger_2350"]
    assert b.manifest["renderers"] == ["esp32_gray2_bin"]
    assert (b.panel["w"], b.panel["h"]) == (264, 176)
    assert (b.panel["native_w"], b.panel["native_h"]) == (264, 176)
    assert b.panel["gamut"] == "gray_4"
    assert not transport_switchable(b)


def test_waveshare_touch_lcd_4_is_a_lit_colour_glass(
    tmp_path: Path, device_schema_path: Path, hardware_schema_path: Path
) -> None:
    """The Waveshare ESP32-S3-Touch-LCD-4 draws its own page on a colour LCD.
    Its kind is what tells the control panel editor the glass is lit: under
    the generic kind it was taken for black and white paper and its preview
    was cut to two inks. It shares the generic kind's protocol so a board
    that paired before the kind existed is moved onto it at its next
    register, and it is never inferred from a wire signature."""
    from app import native_routes
    from app.device_service import kind_protocol

    registry = device_loader.discover(
        REPO_ROOT / "devices",
        schema_path=device_schema_path,
        data_root=tmp_path,
        hardware_dir=REPO_ROOT / "hardware",
        hardware_schema_path=hardware_schema_path,
    )
    assert registry.errors == []
    board = registry.devices["waveshare_esp32s3_touch_lcd_4"]
    assert board.kind_of is None
    assert board.panel is not None
    assert (board.panel["w"], board.panel["h"]) == (480, 480)
    assert board.panel["gamut"] == "rgb16"
    assert kind_protocol(board) == kind_protocol(registry.devices["esp32_client"])
    assert board.manifest["_catalog_entry"]["auto_select"] is False
    assert board.manifest.get("touch") is True
    # 0 is the renderer's lit glass: colour, no inks.
    assert native_routes._glass(board) == (480, 480, 0)
    # The other lit board, which lies down: an ESP32-P4 with an 8 inch glass.
    wide = registry.devices["seeed_reterminal_d1001"]
    assert wide.kind_of is None and wide.manifest.get("touch") is True
    assert kind_protocol(wide) == kind_protocol(registry.devices["esp32_client"])
    assert native_routes._glass(wide) == (1280, 800, 0)


def test_guition_v1_is_a_manual_colour_touch_panel(
    tmp_path: Path, device_schema_path: Path, hardware_schema_path: Path
) -> None:
    """Matching dimensions alone cannot identify the original Guition LCD."""
    from app import native_routes
    from app.device_service import kind_protocol

    registry = device_loader.discover(
        REPO_ROOT / "devices",
        schema_path=device_schema_path,
        data_root=tmp_path,
        hardware_dir=REPO_ROOT / "hardware",
        hardware_schema_path=hardware_schema_path,
    )
    assert registry.errors == []
    board = registry.devices["guition_jc8012p4a1_v1"]
    assert board.kind_of is None
    assert kind_protocol(board) == kind_protocol(registry.devices["esp32_client"])
    assert board.manifest["_catalog_entry"]["auto_select"] is False
    assert board.manifest.get("touch") is True
    assert board.panel is not None
    assert board.panel["orientation"] == "landscape"
    assert board.panel["gamut"] == "rgb16"
    assert native_routes._glass(board) == (1280, 800, 0)


def test_two_unseen_lit_boards_are_manual_colour_glasses(
    tmp_path: Path, device_schema_path: Path, hardware_schema_path: Path
) -> None:
    """The Guition ESP32-S3-4848S040 is a 4 inch square lit touch glass, the
    same size as the Waveshare one. It is chosen by hand and never inferred."""
    from app import native_routes
    from app.device_service import kind_protocol

    registry = device_loader.discover(
        REPO_ROOT / "devices",
        schema_path=device_schema_path,
        data_root=tmp_path,
        hardware_dir=REPO_ROOT / "hardware",
        hardware_schema_path=hardware_schema_path,
    )
    assert registry.errors == []
    board = registry.devices["guition_esp32s3_4848s040"]
    assert board.kind_of is None
    assert kind_protocol(board) == kind_protocol(registry.devices["esp32_client"])
    assert board.manifest["_catalog_entry"]["auto_select"] is False
    assert board.manifest.get("touch") is True
    assert board.panel is not None
    assert board.panel["gamut"] == "rgb16"
    assert native_routes._glass(board) == (480, 480, 0)
    # The Elecrow CrowPanel Advance 7.0, a wide one of the same kind.
    wide = registry.devices["elecrow_crowpanel_advance_70"]
    assert wide.kind_of is None and wide.manifest.get("touch") is True
    assert kind_protocol(wide) == kind_protocol(registry.devices["esp32_client"])
    assert wide.manifest["_catalog_entry"]["auto_select"] is False
    assert native_routes._glass(wide) == (800, 480, 0)


def test_crowpanel_70_basic_is_a_manual_colour_glass_with_no_ota(
    tmp_path: Path, device_schema_path: Path, hardware_schema_path: Path
) -> None:
    """The Elecrow CrowPanel 7.0 (the Basic one) is a lit touch glass the size
    of the Advance 7.0 and a different board: it has a kind of its own, is
    chosen by hand, and says that its 4 MB of flash take no update over the
    air."""
    from app import native_routes
    from app.device_service import kind_protocol

    registry = device_loader.discover(
        REPO_ROOT / "devices",
        schema_path=device_schema_path,
        data_root=tmp_path,
        hardware_dir=REPO_ROOT / "hardware",
        hardware_schema_path=hardware_schema_path,
    )
    assert registry.errors == []
    board = registry.devices["elecrow_crowpanel_70"]
    assert board.kind_of is None
    assert kind_protocol(board) == kind_protocol(registry.devices["esp32_client"])
    entry = board.manifest["_catalog_entry"]
    assert entry["auto_select"] is False
    assert board.manifest.get("touch") is True
    assert board.panel is not None
    assert board.panel["orientation"] == "landscape"
    assert board.panel["gamut"] == "rgb16"
    assert native_routes._glass(board) == (800, 480, 0)
    # Its own build, never the Advance's, and no promise of an update over the air.
    said = json.loads(Path(entry["file"]).read_text(encoding="utf-8"))["description"]
    assert "`elecrow-crowpanel-70`" in said
    assert "elecrow-crowpanel-advance-70" not in said
    assert "no firmware updates over the air" in said
    assert registry.devices["elecrow_crowpanel_advance_70"] is not board


def test_status_led_switch_is_limited_to_supported_boards(
    tmp_path: Path, device_schema_path: Path, hardware_schema_path: Path
) -> None:
    registry = device_loader.discover(
        REPO_ROOT / "devices",
        schema_path=device_schema_path,
        data_root=tmp_path,
        hardware_dir=REPO_ROOT / "hardware",
        hardware_schema_path=hardware_schema_path,
    )
    assert registry.errors == []
    for name in (
        "seeed_reterminal_e1001",
        "seeed_reterminal_e1001_gray",
        "seeed_reterminal_e1002",
        "seeed_reterminal_e1003",
        "seeed_reterminal_e1004",
        "m5stack_papermono",
    ):
        board = registry.devices[name]
        assert board.config_schema["status_led_enabled"]["default"] is True
        assert board.validate_config({"sleep_interval_s": 300, "status_led_enabled": False}) == (
            True,
            None,
        )
        assert not board.validate_config({"sleep_interval_s": 300, "status_led_enabled": "no"})[0]
    assert "status_led_enabled" not in registry.devices["seeed_reterminal_sticky"].config_schema
