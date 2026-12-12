import pytest

from altdock.disconnects import classify_disconnect


@pytest.mark.parametrize("code", [264, 267, 270, 273, 286])
def test_codes_that_rejoining_would_fight_are_not_retried(code: int) -> None:
    assert not classify_disconnect(code).retryable


@pytest.mark.parametrize(
    "code", [256, 260, 266, 268, 269, 271, 272, 274, 275, 276, 277, 278, 279, 280, 284, 285]
)
def test_ordinary_drops_are_retried(code: int) -> None:
    assert classify_disconnect(code).retryable


def test_the_idle_kick_and_unknown_codes_are_described() -> None:
    assert classify_disconnect(278).category == "idle"
    assert classify_disconnect(285).label == "The teleport target could not be reached"
    unknown = classify_disconnect(999)
    assert unknown.retryable and unknown.category == "unknown" and "999" in unknown.label
    assert classify_disconnect(None).retryable


def test_which_drops_mean_the_server_is_gone() -> None:
    for code in (256, 260, 274, 277, 279, 285):  # shutdowns, network, join and teleport failures
        assert classify_disconnect(code).prefer_new_server
    for code in (
        269,
        272,
        278,
    ):  # the idle kick and client-side problems: the server is still there
        assert not classify_disconnect(code).prefer_new_server
    assert (
        not classify_disconnect(999).prefer_new_server
        and not classify_disconnect(None).prefer_new_server
    )
