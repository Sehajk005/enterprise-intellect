"""Network guard for the test suite (spec 2.1.5, AC-2.1-05, NFR-2.1-03).

Every non-live test runs with DNS and connects patched: anything other than loopback or the test
database hosts raises ``NetworkAccessBlocked`` at once (no timeout, no retry). A test that
triggered a block without asking for it fails at teardown, even if the code swallowed the error.
"""

import asyncio.selector_events
import functools
import importlib
import ipaddress
import socket
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlsplit

import pytest

_REAL_GETADDRINFO = socket.getaddrinfo

LOOPBACK_NAMES = frozenset({"localhost"})
GUARD_MARK = "_network_guard_wrapper"


class NetworkAccessBlocked(RuntimeError):
    """Raised instead of reaching a real host. RuntimeError, so nothing retries it."""

    def __init__(self, host: object, port: object) -> None:
        super().__init__(f"network access blocked in tests: {host}:{port}")


class _HasMarkers(Protocol):
    def get_closest_marker(self, name: str) -> object | None: ...


@functools.lru_cache(maxsize=8)
def _allowed_for(dsns: tuple[str, ...]) -> frozenset[str]:
    names = set(LOOPBACK_NAMES)
    for dsn in dsns:
        host = urlsplit(dsn).hostname
        if host:
            names.add(host)
    resolved: set[str] = set()
    for name in names:
        try:
            for info in _REAL_GETADDRINFO(name, None):
                resolved.add(str(info[4][0]))
        except OSError:
            pass
    return frozenset(names | resolved)


def allowed_hosts(dsns: Iterable[str]) -> frozenset[str]:
    """``localhost``, the hosts named in the DSNs, and the IPs those names resolve to."""
    return _allowed_for(tuple(dsns))


def wants_live_network(node: _HasMarkers) -> bool:
    return node.get_closest_marker("live") is not None


def _host_port(address: object) -> tuple[object, object] | None:
    """(host, port) of an inet socket address, or None for anything else (AF_UNIX paths)."""
    if isinstance(address, tuple) and len(address) >= 2:
        return address[0], address[1]
    return None


@dataclass
class NetworkGuard:
    allowed: frozenset[str]
    blocked: list[tuple[str, int | None]] = field(default_factory=list)
    expected: bool = False

    def is_allowed(self, host: object) -> bool:
        if host is None:
            return True
        if isinstance(host, bytes):
            host = host.decode("ascii", "replace")
        if not isinstance(host, str):
            return True
        if host == "" or host in self.allowed:
            return True
        try:
            return ipaddress.ip_address(host.split("%")[0]).is_loopback
        except ValueError:
            return False

    def check(self, host: object, port: object) -> None:
        if self.is_allowed(host):
            return
        shown_port = port if isinstance(port, int) else None
        self.blocked.append((str(host), shown_port))
        raise NetworkAccessBlocked(host, port)

    def _check_address(self, address: object) -> None:
        pair = _host_port(address)
        if pair is not None:
            self.check(*pair)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        guard = self
        real_getaddrinfo = socket.getaddrinfo
        real_connect = socket.socket.connect
        real_connect_ex = socket.socket.connect_ex
        real_ghbn = socket.gethostbyname
        real_ghbn_ex = socket.gethostbyname_ex
        real_ghba = socket.gethostbyaddr
        real_sendto = socket.socket.sendto

        def getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
            guard.check(host, port)
            return real_getaddrinfo(host, port, *args, **kwargs)

        def connect(self: socket.socket, address: Any) -> Any:
            guard._check_address(address)
            return real_connect(self, address)

        def connect_ex(self: socket.socket, address: Any) -> Any:
            guard._check_address(address)
            return real_connect_ex(self, address)

        def gethostbyname(host: Any) -> Any:
            guard.check(host, None)
            return real_ghbn(host)

        def gethostbyname_ex(host: Any) -> Any:
            guard.check(host, None)
            return real_ghbn_ex(host)

        def gethostbyaddr(host: Any) -> Any:
            guard.check(host, None)
            return real_ghba(host)

        def sendto(self: socket.socket, data: Any, *args: Any) -> Any:
            guard._check_address(args[-1])  # sendto(data, addr) / sendto(data, flags, addr)
            return real_sendto(self, data, *args)

        for fn in (
            getaddrinfo,
            connect,
            connect_ex,
            gethostbyname,
            gethostbyname_ex,
            gethostbyaddr,
            sendto,
        ):
            setattr(fn, GUARD_MARK, True)
        monkeypatch.setattr(socket, "gethostbyname", gethostbyname)
        monkeypatch.setattr(socket, "gethostbyname_ex", gethostbyname_ex)
        monkeypatch.setattr(socket, "gethostbyaddr", gethostbyaddr)
        monkeypatch.setattr(socket.socket, "sendto", sendto)
        real_getnameinfo = socket.getnameinfo

        def getnameinfo(sockaddr: Any, flags: int) -> Any:
            if not flags & socket.NI_NUMERICHOST:
                guard._check_address(sockaddr)
            return real_getnameinfo(sockaddr, flags)

        setattr(getnameinfo, GUARD_MARK, True)
        monkeypatch.setattr(socket, "getnameinfo", getnameinfo)

        if sys.platform == "win32":
            from asyncio import windows_events

            real_iocp_sendto = windows_events.IocpProactor.sendto

            def iocp_sendto(
                self: Any, conn: Any, buf: Any, flags: int = 0, addr: Any = None
            ) -> Any:
                if addr is not None:
                    guard._check_address(addr)
                return real_iocp_sendto(self, conn, buf, flags, addr)

            setattr(iocp_sendto, GUARD_MARK, True)
            monkeypatch.setattr(windows_events.IocpProactor, "sendto", iocp_sendto)

        monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
        monkeypatch.setattr(socket.socket, "connect", connect)
        monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)

        for cls in _loop_classes():
            real_sock_connect: Callable[..., Any] = cls.sock_connect

            def make(real: Callable[..., Any]) -> Callable[..., Any]:
                async def sock_connect(self: Any, sock: Any, address: Any) -> Any:
                    guard._check_address(address)
                    return await real(self, sock, address)

                setattr(sock_connect, GUARD_MARK, True)
                return sock_connect

            monkeypatch.setattr(cls, "sock_connect", make(real_sock_connect))

    def assert_clean(self) -> None:
        if self.blocked and not self.expected:
            hosts = ", ".join(f"{h}:{p}" for h, p in self.blocked)
            pytest.fail(f"test tried to reach the network: {hosts}")


def _loop_classes() -> list[Any]:
    classes: list[Any] = [asyncio.selector_events.BaseSelectorEventLoop]
    try:
        proactor = importlib.import_module("asyncio.proactor_events")
    except ImportError:  # pragma: no cover - not on this platform
        return classes
    classes.append(proactor.BaseProactorEventLoop)
    return classes
