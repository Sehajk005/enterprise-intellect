"""Spec 2.1.5, tests 22-32: the network guard that makes the suite offline (AC-2.1-05)."""

import asyncio
import logging
import socket
import sys
import time
from types import SimpleNamespace

import httpx
import pytest

from app.core.config import get_settings
from app.core.usage import UsageEvent
from app.providers.gemini_embeddings import GeminiEmbeddingProvider
from app.providers.pinecone_vectors import PineconeVectorIndex
from tests.network_guard import (
    GUARD_MARK,
    NetworkAccessBlocked,
    NetworkGuard,
    allowed_hosts,
    wants_live_network,
)


class _Recorder:
    def __init__(self) -> None:
        self.events: list[UsageEvent] = []

    async def record(self, event: UsageEvent) -> None:
        self.events.append(event)


def _chain_has_block(exc: BaseException) -> bool:
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, NetworkAccessBlocked):
            return True
        if isinstance(current, BaseExceptionGroup):
            stack.extend(current.exceptions)
        for linked in (current.__cause__, current.__context__):
            if linked is not None:
                stack.append(linked)
    return False


# 22 (EV-18)
def test_AC_2_1_05_ordinary_test_runs_on_fakes_with_guard_installed() -> None:
    import asyncio.proactor_events
    import asyncio.selector_events

    assert get_settings().providers == "fake"
    assert getattr(socket.getaddrinfo, GUARD_MARK, False)
    assert getattr(socket.socket.connect, GUARD_MARK, False)
    assert getattr(socket.socket.connect_ex, GUARD_MARK, False)
    assert getattr(socket.gethostbyname, GUARD_MARK, False)
    assert getattr(socket.gethostbyname_ex, GUARD_MARK, False)
    assert getattr(socket.gethostbyaddr, GUARD_MARK, False)
    assert getattr(socket.socket.sendto, GUARD_MARK, False)
    assert getattr(socket.getnameinfo, GUARD_MARK, False)
    if sys.platform == "win32":
        from asyncio import windows_events

        assert getattr(windows_events.IocpProactor.sendto, GUARD_MARK, False)
    assert getattr(asyncio.selector_events.BaseSelectorEventLoop.sock_connect, GUARD_MARK, False)
    assert getattr(asyncio.proactor_events.BaseProactorEventLoop.sock_connect, GUARD_MARK, False)


# 23 (EV-19)
def test_AC_2_1_05_dns_for_external_host_blocked(network_guard: NetworkGuard) -> None:
    with pytest.raises(NetworkAccessBlocked):
        socket.getaddrinfo("generativelanguage.googleapis.com", 443)
    assert ("generativelanguage.googleapis.com", 443) in network_guard.blocked


def test_AC_2_1_05_gethostbyname_and_udp_sendto_blocked(network_guard: NetworkGuard) -> None:
    with pytest.raises(NetworkAccessBlocked):
        socket.gethostbyname("generativelanguage.googleapis.com")
    with pytest.raises(NetworkAccessBlocked):
        socket.gethostbyname_ex("generativelanguage.googleapis.com")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        with pytest.raises(NetworkAccessBlocked):
            sock.sendto(b"x", ("192.0.2.1", 9))
    finally:
        sock.close()
    assert ("192.0.2.1", 9) in network_guard.blocked


def test_AC_2_1_05_getnameinfo_blocked(network_guard: NetworkGuard) -> None:
    with pytest.raises(NetworkAccessBlocked):
        socket.getnameinfo(("192.0.2.1", 80), 0)
    assert ("192.0.2.1", 80) in network_guard.blocked


async def test_AC_2_1_05_loop_sock_sendto_blocked(network_guard: NetworkGuard) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    try:
        with pytest.raises(NetworkAccessBlocked):
            await asyncio.get_running_loop().sock_sendto(sock, b"x", ("192.0.2.1", 9))
    finally:
        sock.close()
    assert ("192.0.2.1", 9) in network_guard.blocked


# 24
def test_AC_2_1_05_sync_connect_to_public_ip_blocked(network_guard: NetworkGuard) -> None:
    with pytest.raises(NetworkAccessBlocked):
        socket.create_connection(("192.0.2.1", 80), timeout=1)  # TEST-NET-1, never routable
    sock = socket.socket()
    try:
        with pytest.raises(NetworkAccessBlocked):
            sock.connect(("192.0.2.1", 80))
        with pytest.raises(NetworkAccessBlocked):
            sock.connect_ex(("192.0.2.1", 80))
    finally:
        sock.close()
    assert ("192.0.2.1", 80) in network_guard.blocked


# 25
async def test_AC_2_1_05_asyncio_connect_blocked(network_guard: NetworkGuard) -> None:
    with pytest.raises(NetworkAccessBlocked):
        await asyncio.wait_for(asyncio.open_connection("192.0.2.1", 80), 2)
    assert ("192.0.2.1", 80) in network_guard.blocked


# 26
async def test_AC_2_1_05_httpx_async_request_blocked(network_guard: NetworkGuard) -> None:
    with pytest.raises(BaseException) as raised:
        async with httpx.AsyncClient() as client:
            await client.get("http://192.0.2.1/", timeout=2)
    assert _chain_has_block(raised.value)
    assert any(host == "192.0.2.1" for host, _ in network_guard.blocked)


# 27 (NFR-2.1-02)
async def test_AC_2_1_05_real_gemini_provider_cannot_reach_network(
    network_guard: NetworkGuard, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    provider = GeminiEmbeddingProvider.from_settings(get_settings())
    rec = _Recorder()
    started = time.perf_counter()
    with pytest.raises(Exception) as raised:
        await provider.embed_query("x", usage=rec)
    assert time.perf_counter() - started < 5
    assert _chain_has_block(raised.value)
    assert any("google" in host for host, _ in network_guard.blocked)
    assert rec.events == []
    assert "retrying" not in caplog.text


# 28 (NFR-2.1-02)
async def test_AC_2_1_05_real_pinecone_index_cannot_reach_network(
    network_guard: NetworkGuard,
) -> None:
    index = PineconeVectorIndex.from_settings(get_settings())
    started = time.perf_counter()
    try:
        with pytest.raises(Exception) as raised:
            await index.describe_index_stats()
        assert time.perf_counter() - started < 5
        assert _chain_has_block(raised.value)
        assert any("pinecone" in host for host, _ in network_guard.blocked)
    finally:
        await index.aclose()


# 29
async def test_loopback_connections_allowed(network_guard: NetworkGuard) -> None:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        _, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.close()
        sock = await asyncio.to_thread(socket.create_connection, ("127.0.0.1", port), 2)
        sock.close()
    finally:
        server.close()
        await server.wait_closed()
    assert network_guard.blocked == []


# 30 (EV-21)
def test_allowed_hosts_include_database_hosts() -> None:
    allowed = allowed_hosts(
        ["postgresql://u:p@db:5432/x", "postgresql+asyncpg://u:p@pg.internal:5434/y"]
    )
    assert {"localhost", "db", "pg.internal"} <= allowed
    guard = NetworkGuard(allowed)
    assert guard.is_allowed("db")
    assert guard.is_allowed("::1")
    assert guard.is_allowed("127.0.0.5")
    assert not guard.is_allowed("api.pinecone.io")
    assert not guard.is_allowed("192.0.2.1")


# 31
def test_live_marker_policy() -> None:
    live = SimpleNamespace(get_closest_marker=lambda name: object() if name == "live" else None)
    other = SimpleNamespace(get_closest_marker=lambda name: None)
    assert wants_live_network(live) is True
    assert wants_live_network(other) is False


# 32
def test_unexpected_network_attempt_fails_the_test() -> None:
    guard = NetworkGuard(frozenset(), blocked=[("api.pinecone.io", 443)], expected=False)
    with pytest.raises(pytest.fail.Exception, match=r"api\.pinecone\.io"):
        guard.assert_clean()
    guard.expected = True
    guard.assert_clean()
    NetworkGuard(frozenset()).assert_clean()
