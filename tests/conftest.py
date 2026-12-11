"""Fail any test that tries to leave the machine; only the test database is reachable."""

import importlib
import os
import socket
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

LOOPBACK = {"127.0.0.1", "::1", "localhost"}
DATABASE_PORT = 55432


class NetworkBlocked(RuntimeError):
    pass


def _allowed(address: Any) -> bool:
    if isinstance(address, (str, bytes)):
        return True
    return address[0] in LOOPBACK and address[1] == DATABASE_PORT


def _guard(original: Any, position: int) -> Any:
    def guarded(*args: Any, **kwargs: Any) -> Any:
        if not _allowed(args[position]):
            raise NetworkBlocked(f"Test tried to reach {args[position]!r}")
        return original(*args, **kwargs)

    return guarded


def _blocked(*args: Any, **kwargs: Any) -> Any:
    raise NetworkBlocked("Test tried to send a real HTTP request")


@pytest.fixture(autouse=True)
def block_external_network(monkeypatch: pytest.MonkeyPatch) -> None:
    dsn = os.environ.get("TEST_DATABASE_URL")
    if dsn and conninfo_to_dict(dsn).get("host") not in LOOPBACK:
        raise NetworkBlocked("TEST_DATABASE_URL must point at a loopback database")
    monkeypatch.setattr(socket.socket, "connect", _guard(socket.socket.connect, 1))
    monkeypatch.setattr(socket.socket, "connect_ex", _guard(socket.socket.connect_ex, 1))
    monkeypatch.setattr(socket.socket, "sendto", _blocked)
    resolve = socket.getaddrinfo

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host not in LOOPBACK and host is not None:
            raise NetworkBlocked(f"Test tried to resolve {host!r}")
        return resolve(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _blocked)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _blocked)
    for module, owner, method in (
        ("requests.adapters", "HTTPAdapter", "send"),
        ("curl_cffi", "Curl", "perform"),
        ("curl_cffi", "AsyncCurl", "add_handle"),
    ):
        try:
            target = getattr(importlib.import_module(module), owner)
        except ImportError:
            continue
        monkeypatch.setattr(target, method, _blocked)


@pytest.fixture
async def empty_schema() -> AsyncIterator[str]:
    """A DSN whose search_path is a throwaway schema in the real test database."""
    base = os.environ["TEST_DATABASE_URL"]
    name = "test_" + uuid4().hex
    async with await psycopg.AsyncConnection.connect(base, autocommit=True) as connection:
        await connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
        await connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
    try:
        yield make_conninfo(base, options=f"-c search_path={name},public")
    finally:
        async with await psycopg.AsyncConnection.connect(base, autocommit=True) as connection:
            await connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name)))
