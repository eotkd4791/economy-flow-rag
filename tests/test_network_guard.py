import socket

import httpx
import pytest
from conftest import NetworkBlocked


def test_external_and_other_local_ports_are_blocked() -> None:
    for address in (("93.184.216.34", 443), ("127.0.0.1", 8091)):
        with socket.socket() as client, pytest.raises(NetworkBlocked):
            client.connect(address)
    with pytest.raises(NetworkBlocked):
        socket.getaddrinfo("generativelanguage.googleapis.com", 443)


async def test_real_http_transports_are_blocked_but_fakes_work() -> None:
    with pytest.raises(NetworkBlocked):
        httpx.get("https://example.com")
    async with httpx.AsyncClient() as client:
        with pytest.raises(NetworkBlocked):
            await client.get("http://127.0.0.1:8091/health")
    fake = httpx.MockTransport(lambda request: httpx.Response(200))
    async with httpx.AsyncClient(transport=fake) as client:
        assert (await client.get("https://example.com")).status_code == 200
