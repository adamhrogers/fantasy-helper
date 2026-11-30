import ipaddress
import logging
import os
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from fantasy_helper.config import Settings, get_settings
from fantasy_helper.observability.tracing import _QUIET_LOGGERS

_APP_ENV_VARS = sorted(
    {field.alias for field in Settings.model_fields.values() if field.alias is not None}
)


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Tests never see your real .env or any secret exported in your shell."""
    for name in _APP_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)  # so Settings can't find the repo's .env
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def third_party_logs_restored() -> Iterator[None]:
    """The gateway mutes third-party logs for the rest of the process and never restores them
    (observability/tracing.py). A test run is many "processes" in one, so put the levels back
    after each test, here and not in the app."""
    levels = {name: logging.getLogger(name).level for name in _QUIET_LOGGERS}
    yield
    for name, level in levels.items():
        logging.getLogger(name).setLevel(level)


class NetworkBlockedError(RuntimeError):
    """A test tried to reach a computer other than this one."""


class NetworkBlockedLookupError(NetworkBlockedError, socket.gaierror):
    """The same, for the old one-address look-ups (`gethostbyname`, `gethostbyname_ex`). It is also
    a `gaierror`, because urllib's proxy check on macOS makes such a look-up for every host that
    `requests` or botocore build a client for, and catches only that error. The look-up is still
    refused: nothing leaves the computer."""


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host.lower() == "localhost"


def install_network_block(monkeypatch: pytest.MonkeyPatch, database_url: str | None) -> None:
    """Tests may talk to this computer (fake servers on 127.0.0.1 or ::1) and to the test
    database, and nothing else. A test that needs more is wrong: record a fixture or use a fake.

    Looks are blocked too (no DNS for other names), so a name can't be resolved and then reached.
    Covers connect, connect_ex, UDP sends (sendto, sendmsg) and every lookup function
    (getaddrinfo, gethostbyname, gethostbyname_ex, gethostbyaddr, getnameinfo)."""
    database_host = urlsplit(database_url).hostname if database_url else None
    allowed_names = {"", "localhost"} | ({database_host.lower()} if database_host else set())
    allowed_ips: set[str] = set()
    real_getaddrinfo = socket.getaddrinfo
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_gethostbyaddr = socket.gethostbyaddr
    real_getnameinfo = socket.getnameinfo
    real_sendto = socket.socket.sendto
    real_sendmsg = socket.socket.sendmsg

    def check_name(host: Any, error: type[NetworkBlockedError] = NetworkBlockedError) -> None:
        name = host.decode() if isinstance(host, bytes) else host
        if name is not None and not _is_loopback(name) and name.lower() not in allowed_names:
            raise error(f"test tried to look up {name!r}")

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        check_name(host)
        results = real_getaddrinfo(host, *args, **kwargs)
        name = host.decode() if isinstance(host, bytes) else host
        if name is not None and name.lower() in allowed_names - {"", "localhost"}:
            allowed_ips.update(str(r[4][0]) for r in results)
        return results

    def gethostbyname(host: str) -> str:
        check_name(host, NetworkBlockedLookupError)
        return str(real_getaddrinfo(host, None, socket.AF_INET)[0][4][0])

    def gethostbyname_ex(host: str) -> tuple[str, list[str], list[str]]:
        check_name(host, NetworkBlockedLookupError)
        found = real_getaddrinfo(host, None, socket.AF_INET)
        return host, [], [str(r[4][0]) for r in found]

    def gethostbyaddr(address: str) -> Any:
        if not _is_loopback(address):
            raise NetworkBlockedError(f"test tried a reverse look-up of {address!r}")
        return real_gethostbyaddr(address)

    def getnameinfo(sockaddr: Any, flags: int) -> Any:
        if not _is_loopback(str(sockaddr[0])):
            raise NetworkBlockedError(f"test tried a reverse look-up of {sockaddr[0]!r}")
        return real_getnameinfo(sockaddr, flags)

    def check(address: Any) -> None:
        if isinstance(address, (str, bytes)):  # a local socket file
            return
        host = str(address[0])
        if not _is_loopback(host) and host not in allowed_ips:
            raise NetworkBlockedError(f"test tried to connect to {host}")

    def connect(self: socket.socket, address: Any) -> None:
        check(address)
        real_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> int:
        check(address)
        return real_connect_ex(self, address)

    def sendto(self: socket.socket, data: Any, *args: Any) -> int:
        check(args[-1])  # sendto(data, address) or sendto(data, flags, address)
        return real_sendto(self, data, *args)

    def sendmsg(self: socket.socket, buffers: Any, *args: Any) -> int:
        if len(args) >= 3 and args[2] is not None:  # sendmsg(buffers, ancdata, flags, address)
            check(args[2])
        return real_sendmsg(self, buffers, *args)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "gethostbyname", gethostbyname)
    monkeypatch.setattr(socket, "gethostbyname_ex", gethostbyname_ex)
    monkeypatch.setattr(socket, "gethostbyaddr", gethostbyaddr)
    monkeypatch.setattr(socket, "getnameinfo", getnameinfo)
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket.socket, "sendto", sendto)
    monkeypatch.setattr(socket.socket, "sendmsg", sendmsg)


@pytest.fixture(autouse=True)
def block_outside_network(monkeypatch: pytest.MonkeyPatch) -> None:
    install_network_block(monkeypatch, os.environ.get("FH_TEST_DATABASE_URL"))
