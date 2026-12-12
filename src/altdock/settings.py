"""Lower Roblox's CPU/GPU use for background clients: an FPS cap and simpler graphics.

Two files are edited, always with a one-time backup so ``restore`` can undo everything:

* ``%LOCALAPPDATA%\\Roblox\\GlobalBasicSettings_13.xml``: the regular in-game settings
  (``FramerateCap``, and the graphics quality level for ``--potato``).
* ``Versions\\version-*\\ClientSettings\\ClientAppSettings.json``: the FPS flag, plus a small set
  of graphics flags for ``--potato``. Existing keys in that file are preserved.

Roblox must be restarted for changes to apply. Nothing here touches a running process.
"""

from __future__ import annotations

import json
import os
import shutil
import xml.etree.ElementTree as ET  # noqa: S405 - local file written by Roblox itself
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from altdock.errors import ValidationError

GLOBAL_XML = "GlobalBasicSettings_13.xml"
GLOBAL_XML_BACKUP = "GlobalBasicSettings_13.altdock-backup.xml"
FLAGS_JSON = "ClientAppSettings.json"
FLAGS_BACKUP = "ClientAppSettings.altdock-backup.json"
FPS_FLAG = "DFIntTaskSchedulerTargetFps"
PLAYER_EXE = "RobloxPlayerBeta.exe"  # a complete Roblox Player version folder contains this
STUDIO_EXE = "RobloxStudioBeta.exe"  # ...and a Roblox Studio one contains this instead
MAX_XML_BYTES = 2 * 1024 * 1024
MAX_FPS = 1000

POTATO_FLAGS: dict[str, Any] = {
    "DFIntDebugForceQualityLevel": 1,
    "DFPIntTextureQualityOverride": 1,
    "FIntDebugTextureManagerSkipMips": 16,
    "DFFlagTextureQualityOverrideEnabled": "True",
    "FFlagDebugDisableShadowMap": "True",
    "FIntRenderShadowIntensity": 0,
    "FFlagDisablePostFx": "True",
    "FFlagDisableFXAA": "True",
    "FIntRenderGrassHeightScaler": 0,
    "FFlagDebugDisableMaterials": "True",
    "DFIntMaterialQualityLevel": 1,
    "FIntRenderTerrainMipLevel": 4,
    "FFlagDisableTerrainWater": "True",
    "FFlagDebugSkyGray": "True",
    "FFlagDebugDisableParticleEffects": "True",
}
_POTATO_XML = {"GraphicsQualityLevel": "1", "SavedQualityLevel": "1"}


def roblox_directory() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    return (Path(base) if base else Path.home() / "AppData" / "Local") / "Roblox"


@dataclass(slots=True)
class SettingsReport:
    changed: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _atomic_write(path: Path, data: bytes) -> None:
    temp = path.with_name(path.name + ".altdock-tmp")
    temp.write_bytes(data)
    os.replace(temp, path)


def _set_xml_values(path: Path, values: dict[str, str], report: SettingsReport) -> None:
    if not path.is_file():
        report.notes.append(f"{GLOBAL_XML} does not exist yet. Launch Roblox once, then retry.")
        return
    if path.stat().st_size > MAX_XML_BYTES:
        report.notes.append(f"{GLOBAL_XML} is unexpectedly large; left unchanged.")
        return
    try:
        tree = ET.parse(path)  # noqa: S314
    except ET.ParseError:
        report.notes.append(f"{GLOBAL_XML} is unreadable; left unchanged.")
        return
    changed = False
    for name, value in values.items():
        elements = [e for e in tree.iter() if e.get("name") == name]
        if not elements:
            report.notes.append(f"{GLOBAL_XML} has no {name} entry; skipped.")
            continue
        for element in elements:
            if element.text != value:
                element.text = value
                changed = True
    if not changed:
        return
    backup = path.with_name(GLOBAL_XML_BACKUP)
    if not backup.exists():
        shutil.copy2(path, backup)
    temp = path.with_name(path.name + ".altdock-tmp")
    tree.write(temp, encoding="utf-8", xml_declaration=True)
    os.replace(temp, path)
    report.changed.append(f"{GLOBAL_XML}: " + ", ".join(f"{k}={v}" for k, v in values.items()))


def _flag_files(roblox: Path, *, include_studio: bool = False) -> list[Path]:
    versions = roblox / "Versions"
    if not versions.is_dir():
        return []
    # Roblox Studio keeps its own version-* folders in the same place; the player's FPS and
    # graphics flags mean nothing to it, so leave those folders alone.
    return sorted(
        d / "ClientSettings" / FLAGS_JSON
        for d in versions.glob("version-*")
        if d.is_dir() and (include_studio or not (d / STUDIO_EXE).exists())
    )


def _merge_flags(path: Path, flags: dict[str, Any], report: SettingsReport) -> None:
    existing: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            report.notes.append(f"{path} is not valid JSON; left unchanged.")
            return
        if not isinstance(loaded, dict):
            report.notes.append(f"{path} is not a JSON object; left unchanged.")
            return
        existing = loaded
    backup = path.with_name(FLAGS_BACKUP)
    if path.is_file() and not backup.exists():
        shutil.copy2(path, backup)
    elif not path.is_file() and not backup.exists():
        backup.parent.mkdir(parents=True, exist_ok=True)
        backup.write_text("null", encoding="utf-8")  # marker: there was no file originally
    existing.update(flags)
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, json.dumps(existing, indent=2).encode("utf-8"))
    report.changed.append(f"{path.parent.parent.name}: {len(flags)} flag(s)")


def apply_low_resource(
    fps: int, *, potato: bool = False, roblox_dir: Path | None = None
) -> SettingsReport:
    """Cap the frame rate (and optionally simplify graphics) for new Roblox clients."""
    if isinstance(fps, bool) or not isinstance(fps, int) or not 1 <= fps <= MAX_FPS:
        raise ValidationError(f"FPS cap must be a whole number between 1 and {MAX_FPS}.")
    root = roblox_dir or roblox_directory()
    report = SettingsReport()
    xml_values = {"FramerateCap": str(fps)}
    flags: dict[str, Any] = {FPS_FLAG: fps}
    if potato:
        xml_values.update(_POTATO_XML)
        flags.update(POTATO_FLAGS)
    _set_xml_values(root / GLOBAL_XML, xml_values, report)
    files = _flag_files(root)
    if not files:
        report.notes.append("No Roblox version folder found; flag file not written.")
    for path in files:
        _merge_flags(path, flags, report)
    return report


def restore_settings(*, roblox_dir: Path | None = None) -> SettingsReport:
    """Undo ``apply_low_resource`` using the backups it made."""
    root = roblox_dir or roblox_directory()
    report = SettingsReport()
    xml = root / GLOBAL_XML
    xml_backup = root / GLOBAL_XML_BACKUP
    if xml_backup.is_file():
        shutil.copy2(xml_backup, xml)
        xml_backup.unlink()
        report.changed.append(f"restored {GLOBAL_XML}")
    for path in _flag_files(root, include_studio=True):  # undo even what an older altdock did
        backup = path.with_name(FLAGS_BACKUP)
        if not backup.is_file():
            continue
        if backup.read_text(encoding="utf-8").strip() == "null":
            path.unlink(missing_ok=True)  # there was no flag file before altdock
        else:
            shutil.copy2(backup, path)
        backup.unlink()
        report.changed.append(f"restored {path.parent.parent.name}")
    if not report.changed:
        report.notes.append("Nothing to restore (no altdock backups found).")
    return report
