import json
from pathlib import Path

import pytest

from altdock.errors import ValidationError
from altdock.settings import (
    FLAGS_BACKUP,
    FLAGS_JSON,
    FPS_FLAG,
    GLOBAL_XML,
    GLOBAL_XML_BACKUP,
    apply_low_resource,
    restore_settings,
)

XML = (
    '<roblox><Item class="UserGameSettings"><Properties>'
    '<int name="FramerateCap">-1</int><int name="GraphicsQualityLevel">10</int>'
    '<int name="SavedQualityLevel">10</int></Properties></Item></roblox>'
)


def make_roblox(tmp: Path, versions: tuple[str, ...] = ("version-a", "version-b")) -> Path:
    (tmp / GLOBAL_XML).write_text(XML, encoding="utf-8")
    for name in versions:
        (tmp / "Versions" / name).mkdir(parents=True)
    return tmp


def value(root: Path, name: str) -> str | None:
    import xml.etree.ElementTree as ET

    for element in ET.parse(root / GLOBAL_XML).iter():
        if element.get("name") == name:
            return element.text
    return None


def flags(root: Path, version: str) -> dict[str, object]:
    return json.loads((root / "Versions" / version / "ClientSettings" / FLAGS_JSON).read_text())


def test_applies_the_fps_cap_to_the_settings_file_and_every_version(tmp_path: Path) -> None:
    root = make_roblox(tmp_path)
    report = apply_low_resource(20, roblox_dir=root)
    assert value(root, "FramerateCap") == "20"
    assert value(root, "GraphicsQualityLevel") == "10"  # untouched without --potato
    assert flags(root, "version-a")[FPS_FLAG] == 20 and flags(root, "version-b")[FPS_FLAG] == 20
    assert report.changed and (root / GLOBAL_XML_BACKUP).read_text(encoding="utf-8") == XML


def test_potato_mode_also_lowers_graphics(tmp_path: Path) -> None:
    root = make_roblox(tmp_path, ("version-a",))
    apply_low_resource(15, potato=True, roblox_dir=root)
    assert value(root, "GraphicsQualityLevel") == "1" and value(root, "SavedQualityLevel") == "1"
    data = flags(root, "version-a")
    assert (
        data["FFlagDebugDisableShadowMap"] == "True"
        and data["FIntDebugTextureManagerSkipMips"] == 16
    )


def test_existing_flags_are_preserved_and_restored(tmp_path: Path) -> None:
    root = make_roblox(tmp_path, ("version-a",))
    path = root / "Versions" / "version-a" / "ClientSettings" / FLAGS_JSON
    path.parent.mkdir(parents=True)
    path.write_text('{"FFlagMine": "True"}', encoding="utf-8")
    apply_low_resource(30, roblox_dir=root)
    assert flags(root, "version-a") == {"FFlagMine": "True", FPS_FLAG: 30}
    restore_settings(roblox_dir=root)
    assert json.loads(path.read_text()) == {"FFlagMine": "True"}
    assert not path.with_name(FLAGS_BACKUP).exists()


def test_restore_removes_a_flag_file_altdock_created_and_the_xml_changes(tmp_path: Path) -> None:
    root = make_roblox(tmp_path, ("version-a",))
    apply_low_resource(30, roblox_dir=root)
    report = restore_settings(roblox_dir=root)
    assert (root / GLOBAL_XML).read_text(encoding="utf-8") == XML
    assert not (root / "Versions" / "version-a" / "ClientSettings" / FLAGS_JSON).exists()
    assert not (root / GLOBAL_XML_BACKUP).exists() and report.changed


def test_the_first_backup_is_never_overwritten(tmp_path: Path) -> None:
    root = make_roblox(tmp_path, ("version-a",))
    apply_low_resource(30, roblox_dir=root)
    apply_low_resource(10, roblox_dir=root)
    assert (root / GLOBAL_XML_BACKUP).read_text(encoding="utf-8") == XML
    restore_settings(roblox_dir=root)
    assert (root / GLOBAL_XML).read_text(encoding="utf-8") == XML


def test_invalid_json_is_left_alone(tmp_path: Path) -> None:
    root = make_roblox(tmp_path, ("version-a",))
    path = root / "Versions" / "version-a" / "ClientSettings" / FLAGS_JSON
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    report = apply_low_resource(30, roblox_dir=root)
    assert path.read_text() == "{not json" and any("not valid JSON" in n for n in report.notes)


def test_missing_files_produce_notes_not_crashes(tmp_path: Path) -> None:
    report = apply_low_resource(30, roblox_dir=tmp_path)
    assert any("Launch Roblox once" in n for n in report.notes)
    assert any("No Roblox version folder" in n for n in report.notes)
    assert "Nothing to restore" in restore_settings(roblox_dir=tmp_path).notes[0]


@pytest.mark.parametrize("fps", [0, -5, 1001, True, "20"])
def test_invalid_fps_is_rejected(tmp_path: Path, fps: object) -> None:
    with pytest.raises(ValidationError):
        apply_low_resource(fps, roblox_dir=tmp_path)  # type: ignore[arg-type]


def test_studio_version_folders_are_left_alone_but_still_restorable(tmp_path: Path) -> None:
    from altdock.settings import PLAYER_EXE, STUDIO_EXE

    root = make_roblox(tmp_path, ("version-player", "version-studio"))
    (root / "Versions" / "version-player" / PLAYER_EXE).write_bytes(b"p")
    (root / "Versions" / "version-studio" / STUDIO_EXE).write_bytes(b"s")
    apply_low_resource(20, roblox_dir=root)
    assert flags(root, "version-player")[FPS_FLAG] == 20
    assert not (root / "Versions" / "version-studio" / "ClientSettings").exists()
    # a studio folder an older altdock edited is still put back by restore
    studio_flags = root / "Versions" / "version-studio" / "ClientSettings"
    studio_flags.mkdir()
    (studio_flags / FLAGS_JSON).write_text("{}", encoding="utf-8")
    (studio_flags / FLAGS_BACKUP).write_text("null", encoding="utf-8")
    restore_settings(roblox_dir=root)
    assert not (studio_flags / FLAGS_JSON).exists()
