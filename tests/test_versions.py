import os
from pathlib import Path

import pytest

from altdock.settings import PLAYER_EXE, STUDIO_EXE
from altdock.versions import (
    clean_old_versions,
    install_activity,
    player_versions,
    registered_version,
    stale_player_versions,
)

OLD = "version-1111111111111111"
MID = "version-2222222222222222"
NEW = "version-3333333333333333"
STUDIO = "version-4444444444444444"


def cmd(root: Path, name: str) -> str:
    return f'"{root}\\Versions\\{name}\\RobloxPlayerLauncher.exe" %1'.replace("/", "\\")


def make_player(root: Path, name: str, age: int) -> Path:
    """A complete player folder; a bigger ``age`` is an older install."""
    folder = root / "Versions" / name
    folder.mkdir(parents=True)
    exe = folder / PLAYER_EXE
    exe.write_bytes(b"x")
    (folder / "content.bin").write_bytes(b"y" * 10)
    stamp = 2_000_000_000 - age * 1000
    os.utime(exe, (stamp, stamp))
    return folder


def idle() -> set[int]:
    return set()


def no_installer() -> bool:
    return False


def test_registered_version_reads_the_folder_roblox_points_windows_at(tmp_path: Path) -> None:
    assert registered_version(cmd(tmp_path, NEW)) == NEW
    assert registered_version(None) is None and registered_version("") is None
    third_party = r'"C:\Users\me\AppData\Local\Bloxstrap\Bloxstrap.exe" -player "%1"'
    assert registered_version(third_party) is None


def test_player_versions_skip_studio_incomplete_and_odd_folders(tmp_path: Path) -> None:
    make_player(tmp_path, OLD, 30)
    make_player(tmp_path, NEW, 0)
    studio = tmp_path / "Versions" / STUDIO
    studio.mkdir(parents=True)
    (studio / STUDIO_EXE).write_bytes(b"s")
    (tmp_path / "Versions" / "version-5555555555555555").mkdir()  # an install in progress
    (tmp_path / "Versions" / "not-a-version").mkdir()
    assert [d.name for d in player_versions(tmp_path)] == [OLD, NEW]  # oldest first


def test_only_old_player_versions_are_stale(tmp_path: Path) -> None:
    for name, age in ((OLD, 30), (MID, 20), (NEW, 0)):
        make_player(tmp_path, name, age)
    stale = stale_player_versions(tmp_path, cmd(tmp_path, NEW))
    assert sorted(d.name for d in stale) == [OLD, MID]


def test_the_newest_folder_is_kept_even_if_windows_still_points_at_an_older_one(
    tmp_path: Path,
) -> None:
    for name, age in ((OLD, 30), (MID, 10), (NEW, 0)):
        make_player(tmp_path, name, age)
    # an update is registering: the handler still names MID, but NEW is already installed
    stale = stale_player_versions(tmp_path, cmd(tmp_path, MID))
    assert [d.name for d in stale] == [OLD]


@pytest.mark.parametrize("command", [None, r'"C:\Bloxstrap\Bloxstrap.exe" "%1"'])
def test_nothing_is_stale_when_the_current_version_is_unknown(
    tmp_path: Path, command: str | None
) -> None:
    make_player(tmp_path, OLD, 30)
    make_player(tmp_path, NEW, 0)
    assert stale_player_versions(tmp_path, command) == []


def test_nothing_is_stale_when_the_registered_folder_is_missing(tmp_path: Path) -> None:
    make_player(tmp_path, OLD, 30)
    make_player(tmp_path, MID, 10)
    assert stale_player_versions(tmp_path, cmd(tmp_path, NEW)) == []


def test_clean_up_deletes_stale_player_folders_and_never_studio(tmp_path: Path) -> None:
    make_player(tmp_path, OLD, 30)
    make_player(tmp_path, MID, 20)
    make_player(tmp_path, NEW, 0)
    studio = tmp_path / "Versions" / STUDIO
    studio.mkdir(parents=True)
    (studio / STUDIO_EXE).write_bytes(b"s")
    removed = clean_old_versions(
        list_pids=idle,
        installer_running=no_installer,
        roblox_dir=tmp_path,
        command=cmd(tmp_path, NEW),
    )
    assert sorted(removed) == [OLD, MID]
    left = sorted(d.name for d in (tmp_path / "Versions").iterdir())
    assert left == [NEW, STUDIO]


def test_clean_up_waits_while_a_client_or_an_installer_is_running(tmp_path: Path) -> None:
    make_player(tmp_path, OLD, 30)
    make_player(tmp_path, NEW, 0)
    command = cmd(tmp_path, NEW)
    assert (
        clean_old_versions(
            list_pids=lambda: {4242},
            installer_running=no_installer,
            roblox_dir=tmp_path,
            command=command,
        )
        == []
    )
    assert (
        clean_old_versions(
            list_pids=idle, installer_running=lambda: True, roblox_dir=tmp_path, command=command
        )
        == []
    )
    assert (tmp_path / "Versions" / OLD).is_dir()


def test_a_folder_that_cannot_be_removed_is_skipped_not_fatal(tmp_path: Path) -> None:
    make_player(tmp_path, OLD, 30)
    make_player(tmp_path, MID, 20)
    make_player(tmp_path, NEW, 0)

    def remove(path: Path) -> None:
        if path.name == OLD:
            raise PermissionError("in use")
        for child in path.iterdir():
            child.unlink()
        path.rmdir()

    removed = clean_old_versions(
        list_pids=idle,
        installer_running=no_installer,
        roblox_dir=tmp_path,
        command=cmd(tmp_path, NEW),
        remove=remove,
    )
    assert removed == [MID] and (tmp_path / "Versions" / OLD).is_dir()


@pytest.mark.skipif(os.name == "nt", reason="creating symlinks needs privileges on Windows")
def test_a_link_in_the_versions_folder_is_never_followed(tmp_path: Path) -> None:
    precious = tmp_path / "precious"
    precious.mkdir()
    (precious / PLAYER_EXE).write_bytes(b"keep me")
    make_player(tmp_path, NEW, 0)
    (tmp_path / "Versions" / OLD).symlink_to(precious, target_is_directory=True)
    removed = clean_old_versions(
        list_pids=idle,
        installer_running=no_installer,
        roblox_dir=tmp_path,
        command=cmd(tmp_path, NEW),
    )
    assert removed == [] and (precious / PLAYER_EXE).read_bytes() == b"keep me"


def test_install_activity_changes_while_roblox_installs_and_not_while_idle(
    tmp_path: Path,
) -> None:
    roblox, scratch = tmp_path / "Roblox", tmp_path / "temp"
    (roblox / "Downloads").mkdir(parents=True)
    scratch.mkdir()
    make_player(roblox, NEW, 0)

    def snap() -> object:
        return install_activity(roblox, scratch)

    idle_state = snap()
    assert snap() == idle_state  # nothing happening: the same fingerprint every time

    package = roblox / "Downloads" / "RobloxApp.zip"
    package.write_bytes(b"a")
    downloading = snap()
    assert downloading != idle_state  # a package appeared
    package.write_bytes(b"a" * 5000)
    assert snap() != downloading  # ...and is growing

    extracting = snap()
    (roblox / "Versions" / NEW / "more.dll").write_bytes(b"z" * 50)
    assert snap() != extracting  # files are being extracted into the newest folder

    temp_state = snap()
    (scratch / "installer.log").write_text("x", encoding="utf-8")
    assert snap() != temp_state


def test_install_activity_copes_with_missing_folders(tmp_path: Path) -> None:
    assert install_activity(tmp_path / "nothing", tmp_path / "also-nothing") == install_activity(
        tmp_path / "nothing", tmp_path / "also-nothing"
    )


def test_a_folders_own_timestamp_does_not_look_like_install_progress(tmp_path: Path) -> None:
    """On Windows the listing's copy of a folder's time lags and flickers while nothing happens."""
    roblox, scratch = tmp_path / "Roblox", tmp_path / "temp"
    (roblox / "Downloads").mkdir(parents=True)
    scratch.mkdir()
    folder = make_player(roblox, NEW, 0)
    before = install_activity(roblox, scratch)
    for later in (1_900_000_000, 1_900_000_500):
        os.utime(folder, (later, later))  # only the folder's own time changes
        os.utime(roblox / "Downloads", (later, later))
        assert install_activity(roblox, scratch) == before
