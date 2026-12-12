import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from altdock.roblox_logs import LogEvent, LogTailer, RobloxLogs, log_start_time

NAME = "0.700.0.1_20261021T120000Z_Player_ABCDEF_last.log"
DISCONNECT = "2026-10-21T12:00:05.1Z,5.1,7f,6 [FLog::Network] Sending disconnect with reason: 277\n"


def test_tailer_reports_disconnects_with_their_reason(tmp_path: Path) -> None:
    log = tmp_path / NAME
    log.write_text("starting up\n[FLog::Output] hello\n")
    tailer = LogTailer(log)
    assert tailer.poll() == []
    with log.open("a") as f:
        f.write(DISCONNECT)
    assert tailer.poll() == [LogEvent("disconnect", 277)]
    assert tailer.poll() == []  # each line is reported once


def test_tailer_handles_a_line_split_across_reads(tmp_path: Path) -> None:
    log = tmp_path / NAME
    log.write_text(DISCONNECT[:30])
    tailer = LogTailer(log)
    assert tailer.poll() == []
    with log.open("a") as f:
        f.write(DISCONNECT[30:])
    assert tailer.poll() == [LogEvent("disconnect", 277)]


def test_tailer_restarts_when_the_file_is_truncated(tmp_path: Path) -> None:
    log = tmp_path / NAME
    log.write_text("x" * 500 + "\n")
    tailer = LogTailer(log)
    tailer.poll()
    log.write_text(DISCONNECT)  # shorter than before: the file was replaced
    assert tailer.poll() == [LogEvent("disconnect", 277)]


def test_tailer_ignores_unrelated_and_oversized_lines(tmp_path: Path) -> None:
    log = tmp_path / NAME
    log.write_text(
        "disconnect without the right prefix\n" + "y" * 20000 + DISCONNECT.strip() + "\n"
    )
    assert LogTailer(log).poll() == []


def test_tailer_survives_a_missing_file(tmp_path: Path) -> None:
    assert LogTailer(tmp_path / "missing.log").poll() == []


def make_log(directory: Path, name: str, mtime: float) -> None:
    path = directory / name
    path.write_text("")
    os.utime(path, (mtime, mtime))


def test_claim_picks_the_newest_new_player_log(tmp_path: Path) -> None:
    make_log(tmp_path, "1.0_20261021T100000Z_Player_AAA_last.log", 100)
    logs = RobloxLogs(tmp_path)
    before = logs.snapshot()
    make_log(tmp_path, "1.0_20261021T110000Z_Player_BBB_last.log", 200)
    make_log(tmp_path, "1.0_20261021T110100Z_Player_CCC_last.log", 300)
    make_log(tmp_path, "unrelated.log", 400)
    make_log(tmp_path, "1.0_20261021T110200Z_Studio_DDD_last.log", 500)
    tailer = logs.claim(before)
    assert tailer is not None and tailer.path.name.endswith("CCC_last.log")


def test_a_claimed_log_is_not_claimed_twice(tmp_path: Path) -> None:
    logs = RobloxLogs(tmp_path)
    before = logs.snapshot()
    make_log(tmp_path, "1.0_20261021T110000Z_Player_BBB_last.log", 200)
    assert logs.claim(before) is not None
    assert logs.claim(before) is None


def test_claim_finds_nothing_when_no_new_log_appeared(tmp_path: Path) -> None:
    make_log(tmp_path, "1.0_20261021T100000Z_Player_AAA_last.log", 100)
    logs = RobloxLogs(tmp_path)
    assert logs.claim(logs.snapshot()) is None
    assert RobloxLogs(tmp_path / "nope").claim(frozenset()) is None


def test_files_lists_newest_first(tmp_path: Path) -> None:
    make_log(tmp_path, "1.0_20261021T100000Z_Player_AAA_last.log", 100)
    make_log(tmp_path, "1.0_20261021T110000Z_Player_BBB_last.log", 200)
    assert [p.name[-12:] for p in RobloxLogs(tmp_path).files()] == ["BBB_last.log", "AAA_last.log"]


def test_crash_handler_logs_are_never_mistaken_for_the_client_log(tmp_path: Path) -> None:
    """Each client also writes a *_CrashHandler_ log a second later (seen on a real PC)."""
    logs = RobloxLogs(tmp_path)
    before = logs.snapshot()
    make_log(tmp_path, "0.744.0.7441080_20261021T105728Z_Player_FF94A_last.log", 100)
    make_log(tmp_path, "0.744.0.7441080_20261021T105729Z_Player_26C21_CrashHandler_last.log", 101)
    assert logs.snapshot() == {"0.744.0.7441080_20261021T105728Z_Player_FF94A_last.log"}
    tailer = logs.claim(before)
    assert tailer is not None and tailer.path.name.endswith("Player_FF94A_last.log")


def test_crash_handler_logs_are_never_mistaken_for_client_logs(tmp_path: Path) -> None:
    logs = RobloxLogs(tmp_path)
    before = logs.snapshot()
    make_log(tmp_path, "0.744_20261021T105735Z_Player_AC4DD_last.log", 100)
    make_log(tmp_path, "0.744_20261021T105736Z_Player_13ADB_CrashHandler_last.log", 200)  # newer
    tailer = logs.claim(before)
    assert tailer is not None and tailer.path.name.endswith("AC4DD_last.log")
    assert all("CrashHandler" not in p.name for p in logs.files())


T0 = datetime(2026, 10, 21, 10, 57, 28, tzinfo=UTC)


def stamped(seconds: float, ident: str) -> str:
    return f"0.744_{(T0 + timedelta(seconds=seconds)):%Y%m%dT%H%M%S}Z_Player_{ident}_last.log"


def test_the_start_time_is_read_from_the_file_name() -> None:
    assert log_start_time("0.744.0.7441080_20261021T105728Z_Player_FF94A_last.log") == T0
    assert log_start_time("nonsense.log") is None
    assert log_start_time("0.7_20269999T999999Z_Player_X_last.log") is None


def test_each_launch_claims_its_own_log_even_if_later_logs_already_exist(tmp_path: Path) -> None:
    """The bug seen on a real PC: the first account stole the third account's (newest) log."""
    logs = RobloxLogs(tmp_path)
    before1 = logs.snapshot()
    make_log(tmp_path, stamped(1, "AAA"), 100)
    before2 = logs.snapshot()
    make_log(tmp_path, stamped(8, "BBB"), 200)
    before3 = logs.snapshot()
    make_log(tmp_path, stamped(15, "CCC"), 300)  # the newest, and the one that used to be stolen
    # All three logs exist before anybody claims, and claims happen in launch order.
    one = logs.claim(before1, T0)
    two = logs.claim(before2, T0 + timedelta(seconds=7))
    three = logs.claim(before3, T0 + timedelta(seconds=14))
    assert one is not None and one.path.name == stamped(1, "AAA")
    assert two is not None and two.path.name == stamped(8, "BBB")
    assert three is not None and three.path.name == stamped(15, "CCC")


def test_a_claim_ignores_logs_from_before_the_launch(tmp_path: Path) -> None:
    logs = RobloxLogs(tmp_path)
    before = logs.snapshot()
    make_log(tmp_path, stamped(-600, "OLD"), 50)  # created long before this launch began
    assert logs.claim(before, T0) is None  # nothing from this launch yet: try again later
    make_log(tmp_path, stamped(2, "NEW"), 60)
    tailer = logs.claim(before, T0)
    assert tailer is not None and tailer.path.name == stamped(2, "NEW")


def test_a_log_stamped_a_second_before_the_launch_moment_still_counts(tmp_path: Path) -> None:
    logs = RobloxLogs(tmp_path)
    before = logs.snapshot()
    make_log(tmp_path, stamped(-1, "EDGE"), 50)  # timestamps have one-second resolution
    assert logs.claim(before, T0) is not None


def test_disconnect_events_carry_the_relevant_lines_before_them(tmp_path: Path) -> None:
    log = tmp_path / NAME
    log.write_text(
        "boring line\n"
        "[FLog::Network] Connection lost - server shutting down\n"
        "another boring line\n"
        "[FLog::Network] Idle timeout reached\n" + DISCONNECT
    )
    (event,) = LogTailer(log).poll()
    assert event.code == 277
    assert event.context == (
        "[FLog::Network] Connection lost - server shutting down",
        "[FLog::Network] Idle timeout reached",
    )
    assert event == LogEvent("disconnect", 277)  # context is informational, not part of equality


def test_the_server_a_client_joined_is_read_from_its_log(tmp_path: Path) -> None:
    log = tmp_path / NAME
    log.write_text(
        "2026-10-31T19:03:00Z [FLog::Output] ! Joining game "
        "'0a1b2c3d-1111-2222-3333-444455556666' place 987654321 at 1.2.3.4\n" + DISCONNECT
    )
    joined, dropped = LogTailer(log).poll()
    assert (joined.kind, joined.job_id, joined.place_id) == (
        "joined",
        "0a1b2c3d-1111-2222-3333-444455556666",
        987654321,
    )
    assert dropped == LogEvent("disconnect", 277)  # order is kept: joined first, then the drop


def test_version_clues_pick_out_version_and_channel_lines_only(tmp_path: Path) -> None:
    from altdock.roblox_logs import LogTailer

    log = tmp_path / "0.748.685.7480021_20261119T164543Z_Player_AB12C_last.log"
    log.write_text(
        "\n".join(
            [
                "[FLog::Output] ! Joining game 'abc' place 1",
                "[FLog::Network] RccVersion 0.748.0.7481526 differs from the client's",
                "[FLog::Network] RccVersion 0.748.0.7481526 differs from the client's",  # repeat
                "[FLog::Updater] channel is production",
                "[FLog::Network] authentication ticket channel XYZ",  # looks like a credential
                "[FLog::Graphics] frame time 16ms",
            ]
        ),
        encoding="utf-8",
    )
    clues = LogTailer(log).version_clues()
    assert clues == [
        "[FLog::Network] RccVersion 0.748.0.7481526 differs from the client's",
        "[FLog::Updater] channel is production",
    ]
    assert LogTailer(tmp_path / "missing.log").version_clues() == []


def test_version_clues_are_capped_and_shortened(tmp_path: Path) -> None:
    from altdock.roblox_logs import LogTailer

    log = tmp_path / "x_Player_1_last.log"
    log.write_text("\n".join(f"channel line {i} " + "z" * 500 for i in range(50)), encoding="utf-8")
    clues = LogTailer(log).version_clues(limit=4)
    assert len(clues) == 4 and all(len(c) <= 220 for c in clues)


def test_a_teleport_is_reported_and_the_login_ticket_in_its_line_is_never_quoted(
    tmp_path: Path,
) -> None:
    log = tmp_path / NAME
    secret = "SECRETVALUE123"
    log.write_text(
        "2026-10-31T19:03:00Z [FLog::UgcExperienceController] UgcExperienceController: doTeleport: "
        'joinScriptUrl https://assetgame.roblox.com/Game/Join.ashx?ticketVersion=2&ticket={"ClientTicket":"'
        + secret
        + '","UserId":1}\n'
        + DISCONNECT
    )
    events = LogTailer(log).poll()
    assert [e.kind for e in events] == ["teleport", "disconnect"]
    context = " ".join(events[1].context)
    assert (
        secret not in context and "ticket=[hidden]" in context
    )  # the ticket is scrubbed from what altdock shows
