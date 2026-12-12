import os
import sys
from pathlib import Path

import pytest

from altdock.errors import LaunchError, UnsupportedPlatformError, ValidationError
from altdock.launcher import (
    DirectLauncher,
    WindowsLauncher,
    build_launch_uri,
    is_valid_launch_uri,
    roblox_protocol_registered,
)
from altdock.security.secret import Secret
from altdock.servers import ServerTarget


def uri(ticket: str = "TICKET_abc-123", place: int = 12345) -> str:
    return build_launch_uri(Secret(ticket), place, now=lambda: 1700000000.5).reveal()


def test_uri_layout() -> None:
    assert uri() == (
        "roblox-player:1+launchmode:play+gameinfo:TICKET_abc-123"
        "+launchtime:1700000000500"
        "+placelauncherurl:https%3A%2F%2Fassetgame.roblox.com%2Fgame%2FPlaceLauncher.ashx"
        "%3Frequest%3DRequestGame%26placeId%3D12345"
    )


def test_generated_uris_pass_the_launch_validator() -> None:
    assert is_valid_launch_uri(uri())


def test_uri_secret_hides_the_ticket() -> None:
    secret = build_launch_uri(Secret("TICKET_abc-123"), 1)
    assert "TICKET_abc-123" not in repr(secret) and "TICKET_abc-123" not in str(secret)


@pytest.mark.parametrize(
    "ticket", ["", "has space", "a+b", "semi;colon", 'quote"', "x" * 4097, "new\nline"]
)
def test_unusable_tickets_are_rejected(ticket: str) -> None:
    with pytest.raises(ValidationError):
        build_launch_uri(Secret(ticket), 1)


@pytest.mark.parametrize("place", [0, -5, True])
def test_bad_place_ids_are_rejected(place: int) -> None:
    with pytest.raises(ValidationError):
        build_launch_uri(Secret("T"), place)


@pytest.mark.parametrize(
    "bad",
    [
        "calc.exe",
        "C:\\Windows\\System32\\cmd.exe",
        "https://evil.example/x",
        "roblox-player:1+launchmode:play+ x",  # whitespace
        "roblox-player:1+launchmode:play+x&calc",  # shell metacharacter
        "roblox-player:1+launchmode:play+x\r\nnew",
        "roblox-player:2+launchmode:edit+x",
        "xroblox-player:1+launchmode:play+x",
        "roblox-player:1+launchmode:play+",
        "",
    ],
)
def test_validator_rejects_anything_but_a_play_uri(bad: str) -> None:
    assert not is_valid_launch_uri(bad)


@pytest.mark.skipif(sys.platform == "win32", reason="only meaningful off Windows")
def test_launching_is_unavailable_off_windows() -> None:
    assert not roblox_protocol_registered()
    with pytest.raises(UnsupportedPlatformError):
        WindowsLauncher().launch(Secret(uri()))


def test_a_specific_server_is_requested_with_its_job_id() -> None:
    job = "0a1b2c3d-1111-2222-3333-444455556666"
    value = build_launch_uri(
        Secret("T"), 12345, now=lambda: 1.0, server=ServerTarget("job", None, job)
    ).reveal()
    assert value.endswith(f"RequestGame%26placeId%3D12345%26gameId%3D{job}")
    assert is_valid_launch_uri(value)


def test_a_private_server_uses_request_private_game_with_the_link_code() -> None:
    target = ServerTarget("private", 777, None, "0123456789abcdef")
    value = build_launch_uri(Secret("T"), 12345, now=lambda: 1.0, server=target).reveal()
    assert (
        "RequestPrivateGame%26placeId%3D777%26linkCode%3D0123456789abcdef" in value
    )  # place overridden
    assert "RequestGame%26" not in value and is_valid_launch_uri(value)


def test_unsafe_server_values_are_rejected() -> None:
    for bad in (
        ServerTarget("job", None, "bad id"),
        ServerTarget("job", None, "a&b"),
        ServerTarget("job", None, ""),
        ServerTarget("private", None, None, "short"),
        ServerTarget("private", None, None, "x" * 200),
        ServerTarget("private", -1, None, "0123456789abcdef"),
        ServerTarget("teleport"),
    ):
        with pytest.raises(ValidationError):
            build_launch_uri(Secret("T"), 1, server=bad)


def test_a_channel_is_sent_like_roblox_coms_own_play_button() -> None:
    plain = uri()
    pinned = build_launch_uri(
        Secret("TICKET_abc-123"), 12345, now=lambda: 1700000000.5, channel="production"
    ).reveal()
    assert pinned == plain + "+channel:production"  # nothing else about the link changes
    assert is_valid_launch_uri(pinned)


@pytest.mark.parametrize("channel", ["bad channel", "a/b", "x" * 41, "a%26b", "c:d", "q?"])
def test_an_unusual_channel_is_rejected(channel: str) -> None:
    with pytest.raises(ValidationError):
        build_launch_uri(Secret("TICKET_abc-123"), 12345, channel=channel)


# ---- DirectLauncher: start the right build's own launcher ---------------------------------------


def _roblox(tmp_path: Path) -> tuple[Path, str]:
    """A Roblox folder with a registered build (aaa) and the build to start (bbb)."""
    versions = tmp_path / "Roblox" / "Versions"
    for name in ("version-aaaaaaaa", "version-bbbbbbbb"):
        folder = versions / name
        folder.mkdir(parents=True)
        (folder / "RobloxPlayerLauncher.exe").write_bytes(b"x")
        (folder / "RobloxPlayerBeta.exe").write_bytes(b"x")
    command = f'"{versions / "version-aaaaaaaa" / "RobloxPlayerLauncher.exe"}" %1'
    return versions, command


class _Fallback:
    def __init__(self) -> None:
        self.opened: list[str] = []

    def launch(self, uri: Secret) -> None:
        self.opened.append(uri.reveal())


def _direct(command: str | None) -> tuple[DirectLauncher, _Fallback, list[tuple[list[str], dict]]]:
    fallback, started = _Fallback(), []

    def popen(args: list[str], **kwargs: object) -> None:
        started.append((args, kwargs))

    return DirectLauncher(fallback, command=lambda: command, popen=popen), fallback, started


def _uri() -> Secret:
    return build_launch_uri(Secret("TICKET_abc-123"), 12345, now=lambda: 1700000000.5)


def test_the_target_builds_own_launcher_is_started_with_only_the_launch_link(
    tmp_path: Path,
) -> None:
    versions, command = _roblox(tmp_path)
    launcher, fallback, started = _direct(command)
    launcher.set_target("version-bbbbbbbb")
    assert launcher.active
    launcher.launch(_uri())
    exe = str(versions / "version-bbbbbbbb" / "RobloxPlayerLauncher.exe")
    assert [a for a, _ in started] == [[exe, _uri().reveal()]]  # the link is the only argument
    kwargs = started[0][1]
    assert kwargs["shell"] is False and "creationflags" in kwargs
    assert fallback.opened == []


def test_without_a_target_or_when_switched_off_windows_link_is_used(tmp_path: Path) -> None:
    _, command = _roblox(tmp_path)
    launcher, fallback, started = _direct(command)
    launcher.launch(_uri())  # nothing learned yet
    assert not launcher.active and started == [] and len(fallback.opened) == 1
    launcher.set_target("version-bbbbbbbb")
    launcher.disable()
    launcher.launch(_uri())
    assert not launcher.active and started == [] and len(fallback.opened) == 2


@pytest.mark.parametrize(
    "command",
    [
        None,
        "",
        r'"C:\Users\me\AppData\Local\Bloxstrap\Bloxstrap.exe" -player "%1"',
        r'"C:\Windows\System32\cmd.exe" /c start %1',
        r'"C:\Roblox\Versions\version-aaa\Evil.exe" %1',  # not Roblox's launcher file
        r'"C:\Roblox\Versions\version-aaa\RobloxPlayerLauncher.exe" %1 --extra-flag',
    ],
)
def test_only_roblox_own_link_shape_is_ever_mirrored(tmp_path: Path, command: str | None) -> None:
    _roblox(tmp_path)
    launcher, fallback, started = _direct(command)
    launcher.set_target("version-bbbbbbbb")
    launcher.launch(_uri())
    assert not launcher.active and started == [] and len(fallback.opened) == 1


def test_a_missing_or_incomplete_target_folder_is_not_started(tmp_path: Path) -> None:
    versions, command = _roblox(tmp_path)
    launcher, fallback, started = _direct(command)
    launcher.set_target("version-cccccccc")  # not installed
    launcher.launch(_uri())
    (versions / "version-bbbbbbbb" / "RobloxPlayerBeta.exe").unlink()  # half installed
    launcher.set_target("version-bbbbbbbb")
    launcher.launch(_uri())
    assert started == [] and len(fallback.opened) == 2


@pytest.mark.parametrize("name", ["../version-bbbbbbbb", "version-bb bb", "x", "version-", "a/b"])
def test_an_odd_target_name_is_ignored(tmp_path: Path, name: str) -> None:
    _, command = _roblox(tmp_path)
    launcher, _, started = _direct(command)
    launcher.set_target(name)
    launcher.launch(_uri())
    assert launcher.target is None and started == []


def test_an_unexpected_launch_link_is_refused_before_anything_is_started(tmp_path: Path) -> None:
    _, command = _roblox(tmp_path)
    launcher, fallback, started = _direct(command)
    launcher.set_target("version-bbbbbbbb")
    with pytest.raises(ValidationError):
        launcher.launch(Secret("roblox-player:1+launchmode:play & calc.exe"))
    assert started == [] and fallback.opened == []


@pytest.mark.skipif(os.name == "nt", reason="creating symlinks needs privileges on Windows")
def test_a_linked_target_folder_is_never_started(tmp_path: Path) -> None:
    versions, command = _roblox(tmp_path)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "RobloxPlayerLauncher.exe").write_bytes(b"x")
    (outside / "RobloxPlayerBeta.exe").write_bytes(b"x")
    (versions / "version-dddddddd").symlink_to(outside, target_is_directory=True)
    launcher, fallback, started = _direct(command)
    launcher.set_target("version-dddddddd")
    launcher.launch(_uri())
    assert started == [] and len(fallback.opened) == 1


def test_a_start_failure_is_reported_as_a_launch_error(tmp_path: Path) -> None:
    _, command = _roblox(tmp_path)

    def popen(*_a: object, **_k: object) -> None:
        raise OSError("blocked")

    launcher = DirectLauncher(_Fallback(), command=lambda: command, popen=popen)
    launcher.set_target("version-bbbbbbbb")
    with pytest.raises(LaunchError):
        launcher.launch(_uri())


def test_roblox_game_client_form_of_the_link_is_mirrored_too(tmp_path: Path) -> None:
    versions, _ = _roblox(tmp_path)
    command = f'"{versions / "version-aaaaaaaa" / "RobloxPlayerBeta.exe"}" %1'
    launcher, _, started = _direct(command)
    launcher.set_target("version-bbbbbbbb")
    launcher.launch(_uri())
    exe = str(versions / "version-bbbbbbbb" / "RobloxPlayerBeta.exe")
    assert [a for a, _ in started] == [[exe, _uri().reveal()]]


def test_the_reason_direct_starting_is_unavailable_is_reported(tmp_path: Path) -> None:
    versions, command = _roblox(tmp_path)
    launcher, _, _ = _direct(command)
    assert "not known yet" in (launcher.why_inactive() or "")
    launcher.set_target("version-cccccccc")
    assert "is not installed" in (launcher.why_inactive() or "")
    (versions / "version-bbbbbbbb" / "RobloxPlayerBeta.exe").unlink()
    launcher.set_target("version-bbbbbbbb")
    assert "is incomplete" in (launcher.why_inactive() or "")
    (versions / "version-bbbbbbbb" / "RobloxPlayerBeta.exe").write_bytes(b"x")
    assert launcher.why_inactive() is None
    launcher.disable()
    assert "switched off" in (launcher.why_inactive() or "")


def test_an_unusual_link_is_described_without_the_users_name_or_version_ids() -> None:
    command = r'"C:\Users\Someone\AppData\Local\Bloxstrap\Bloxstrap.exe" -player "%1"'
    launcher, _, _ = _direct(command)
    launcher.set_target("version-bbbbbbbb")
    reason = launcher.why_inactive() or ""
    assert "Bloxstrap.exe" in reason and "Someone" not in reason
    roblox_like = r'"C:\Users\Someone\AppData\Local\Roblox\Versions\version-abc123\Other.exe" %1'
    other, _, _ = _direct(roblox_like)
    other.set_target("version-bbbbbbbb")
    text = other.why_inactive() or ""
    assert "Someone" not in text and "abc123" not in text and "Other.exe" in text


def test_the_link_exactly_as_roblox_registers_it_is_recognised() -> None:
    """The real registry value (a Windows path to the game client), not a test-shaped one."""
    command = (
        r'"C:\Users\Someone\AppData\Local\Roblox\Versions\version-2c6fd5e09aaf4cfa'
        r'\RobloxPlayerBeta.exe" %1'
    )
    launcher, _, _ = _direct(command)
    launcher.set_target("version-2c6fd5e09aaf4cfa")
    reason = launcher.why_inactive() or ""
    # Off here only because that Windows folder does not exist on the machine running the test,
    # never because the link was thought not to be Roblox's own.
    assert "usual form" not in reason and "is not installed" in reason
