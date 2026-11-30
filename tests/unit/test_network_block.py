"""The fixture in tests/conftest.py that stops tests reaching any computer but this one."""

import socket

import pytest

from tests.conftest import NetworkBlockedError, install_network_block
from tests.fake_servers import FakeClaude


def test_connecting_to_another_computer_is_blocked() -> None:
    # A documentation address (RFC 5737): nothing is ever sent, the fixture stops it first.
    with socket.socket() as sock, pytest.raises(NetworkBlockedError):
        sock.connect(("192.0.2.1", 443))


def test_connect_ex_is_blocked_too() -> None:
    with socket.socket() as sock, pytest.raises(NetworkBlockedError):
        sock.connect_ex(("192.0.2.1", 443))


def test_looking_up_another_name_is_blocked() -> None:
    with pytest.raises(NetworkBlockedError):
        socket.getaddrinfo("api.anthropic.com", 443)


def test_a_server_on_this_computer_still_works() -> None:
    server = FakeClaude()
    try:
        with socket.create_connection(("127.0.0.1", server._server.server_port), timeout=5):
            pass
        socket.getaddrinfo("localhost", server._server.server_port)
    finally:
        server.close()


def test_ipv6_other_computer_is_blocked() -> None:
    # A documentation address (RFC 3849).
    with socket.socket(socket.AF_INET6) as sock, pytest.raises(NetworkBlockedError):
        sock.connect(("2001:db8::1", 443))
    with socket.socket(socket.AF_INET6) as sock, pytest.raises(NetworkBlockedError):
        sock.connect_ex(("2001:db8::1", 443, 0, 0))


def test_ipv6_loopback_is_allowed() -> None:
    server = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
    try:
        try:
            server.bind(("::1", 0))
        except OSError:
            pytest.skip("this computer has no IPv6 loopback")
        port = server.getsockname()[1]
        with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as sender:
            sender.sendto(b"x", ("::1", port))
    finally:
        server.close()


def test_udp_sendto_to_another_computer_is_blocked() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        with pytest.raises(NetworkBlockedError):
            sock.sendto(b"x", ("192.0.2.1", 53))
        with pytest.raises(NetworkBlockedError):
            sock.sendto(b"x", 0, ("192.0.2.1", 53))


def test_udp_sendmsg_to_another_computer_is_blocked() -> None:
    with (
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock,
        pytest.raises(NetworkBlockedError),
    ):
        sock.sendmsg([b"x"], [], 0, ("192.0.2.1", 53))


def test_udp_to_this_computer_is_allowed() -> None:
    with (
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server,
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender,
    ):
        server.bind(("127.0.0.1", 0))
        port = server.getsockname()[1]
        sender.sendto(b"x", ("127.0.0.1", port))
        sender.sendmsg([b"y"], [], 0, ("127.0.0.1", port))


def test_the_other_lookup_functions_are_blocked() -> None:
    with pytest.raises(NetworkBlockedError):
        socket.gethostbyname("api.anthropic.com")
    with pytest.raises(NetworkBlockedError):
        socket.gethostbyname_ex("api.anthropic.com")
    with pytest.raises(NetworkBlockedError):
        socket.gethostbyaddr("192.0.2.1")
    with pytest.raises(NetworkBlockedError):
        socket.getnameinfo(("192.0.2.1", 80), 0)


def test_a_reverse_lookup_of_this_computer_is_allowed() -> None:
    host, _port = socket.getnameinfo(("127.0.0.1", 80), 0)
    assert host


def test_the_old_lookups_are_refused_but_urllibs_proxy_check_survives_them() -> None:
    # urllib (used by requests and botocore) catches only gaierror around its look-up.
    from urllib.request import proxy_bypass

    with pytest.raises(socket.gaierror):
        socket.gethostbyname("api.anthropic.com")
    with pytest.raises(socket.gaierror):
        socket.gethostbyname_ex("api.anthropic.com")
    proxy_bypass("api.anthropic.com")  # must neither raise nor leave the computer


def test_the_lookup_functions_still_answer_for_this_computer() -> None:
    assert socket.gethostbyname("localhost").startswith("127.")
    assert "127.0.0.1" in socket.gethostbyname_ex("localhost")[2]


def test_the_test_database_host_is_the_only_other_one_allowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Runs the block itself with a database URL, on stand-ins for the real network calls."""
    reached: list[str] = []
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.7", 5432))],
    )
    monkeypatch.setattr(socket.socket, "connect", lambda self, address: reached.append(address[0]))
    install_network_block(monkeypatch, "postgresql://u:p@db.example.test:5432/fh_test")

    # The database host resolves, and only the address it resolved to can be reached.
    assert socket.getaddrinfo("db.example.test", 5432)
    with socket.socket() as sock:
        sock.connect(("192.0.2.7", 5432))
        assert reached == ["192.0.2.7"]
        with pytest.raises(NetworkBlockedError):
            sock.connect(("192.0.2.8", 5432))
    with pytest.raises(NetworkBlockedError):
        socket.getaddrinfo("other.example.test", 5432)
    assert reached == ["192.0.2.7"]


def test_without_a_database_url_no_other_host_is_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.7", 5432))],
    )
    install_network_block(monkeypatch, None)
    with pytest.raises(NetworkBlockedError):
        socket.getaddrinfo("db.example.test", 5432)
