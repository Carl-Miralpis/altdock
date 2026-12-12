import socket

from altdock.connectivity import HOST, PORT, internet_available


class FakeConnection:
    def __enter__(self) -> "FakeConnection":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def test_online_means_a_tcp_connection_to_roblox_succeeds_and_nothing_is_sent() -> None:
    seen: list[tuple[tuple[str, int], float]] = []

    def connect(address: tuple[str, int], timeout: float) -> FakeConnection:
        seen.append((address, timeout))
        return FakeConnection()

    assert internet_available(connect=connect) is True
    assert seen == [((HOST, PORT), 3.0)] and (HOST, PORT) == ("auth.roblox.com", 443)


def test_any_network_error_means_offline() -> None:
    def refuse(address: tuple[str, int], timeout: float) -> FakeConnection:
        raise OSError("network unreachable")

    def dns_failure(address: tuple[str, int], timeout: float) -> FakeConnection:
        raise socket.gaierror("no such host")

    assert internet_available(connect=refuse) is False
    assert internet_available(connect=dns_failure) is False
