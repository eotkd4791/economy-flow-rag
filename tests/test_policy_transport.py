import logging
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from economy_flow_rag.collection_policy import PolicyRejected, PolicySkip, SourcePolicy
from economy_flow_rag.policy_transport import PolicyTransport


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def policy(*hosts: str, terms: str = "allowed") -> SourcePolicy:
    return SourcePolicy.model_validate(
        {"allowed_hosts": list(hosts or ("example.org",)), "terms": terms}
    )


def transport(
    respond: Callable[[httpx.Request], httpx.Response], clock: Clock, address: str = "93.184.216.34"
) -> PolicyTransport:
    def resolve(host: str, port: int) -> list[Any]:
        return [(None, None, None, None, (address, port))]

    return PolicyTransport(
        httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        clock=clock,
        sleep=clock.sleep,
        resolve=resolve,
    )


def site(robots: int | str = 404, **pages: httpx.Response):
    seen: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/robots.txt":
            if isinstance(robots, int):
                return httpx.Response(robots)
            return httpx.Response(200, text=robots)
        return pages.get(request.url.path.strip("/"), httpx.Response(200, content=b"ok"))

    return respond, seen


async def test_disallowed_path_is_skipped_and_logged_without_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    respond, seen = site("User-agent: *\nDisallow: /api/")
    clock = Clock()
    with caplog.at_level(logging.WARNING), pytest.raises(PolicySkip, match="robots_denied"):
        await transport(respond, clock).fetch(
            "https://example.org/api/SECRET/json?api_key=SECRET", policy(), secrets=("SECRET",)
        )
    assert seen == ["https://example.org/robots.txt"]
    assert "robots_denied" in caplog.text and "SECRET" not in caplog.text


@pytest.mark.parametrize("status", [401, 403, 500])
async def test_unreadable_robots_fails_closed(status: int) -> None:
    respond, _ = site(status)
    with pytest.raises(PolicySkip, match="robots_unavailable"):
        await transport(respond, Clock()).fetch("https://example.org/a", policy())


async def test_robots_follows_same_host_redirects_and_fails_closed_off_host() -> None:
    def respond_to(location: str, final: httpx.Response):
        def respond(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/robots.txt":
                return httpx.Response(302, headers={"location": location})
            if request.url.path == "/error.html":
                return final
            return httpx.Response(200, content=b"ok")

        return respond

    html = httpx.Response(200, text="<html>error</html>")
    fetched = await transport(respond_to("/error.html", html), Clock()).fetch(
        "https://example.org/a", policy()
    )
    assert fetched.content == b"ok"
    denied = httpx.Response(200, text="User-agent: *\nDisallow: /a")
    with pytest.raises(PolicySkip, match="robots_denied"):
        await transport(respond_to("/error.html", denied), Clock()).fetch(
            "https://example.org/a", policy()
        )
    with pytest.raises(PolicySkip, match="robots_unavailable"):
        await transport(respond_to("https://other.org/robots.txt", html), Clock()).fetch(
            "https://example.org/a", policy()
        )


async def test_robots_client_errors_mean_no_rules_but_auth_errors_fail_closed() -> None:
    respond, _ = site(400)
    fetched = await transport(respond, Clock()).fetch("https://example.org/a", policy())
    assert fetched.content == b"ok"


async def test_robots_exception_applies_only_to_the_library_gate() -> None:
    respond, seen = site("User-agent: *\nDisallow: /")
    exempt = SourcePolicy.model_validate(
        {"allowed_hosts": ["example.org"], "terms": "allowed", "robots": "ignore"}
    )
    client = transport(respond, Clock())
    await client.authorize("https://example.org/a", exempt)
    assert seen == []
    with pytest.raises(PolicySkip, match="robots_denied"):
        await client.fetch("https://example.org/a", exempt)


async def test_unverified_terms_unknown_hosts_and_blocked_domains_send_nothing() -> None:
    respond, seen = site()
    client = transport(respond, Clock())
    with pytest.raises(PolicySkip, match="policy_unverified"):
        await client.fetch("https://example.org/a", policy(terms="unverified"))
    with pytest.raises(PolicySkip, match="host_not_allowed"):
        await client.fetch("https://other.org/a", policy())
    with pytest.raises(PolicyRejected):
        await client.fetch("https://x.com/a", policy())
    assert seen == []


async def test_requests_to_a_domain_group_are_spaced_and_robots_is_cached() -> None:
    respond, seen = site("User-agent: *\nCrawl-delay: 5")
    clock = Clock()
    client = transport(respond, clock)
    rule = policy("www.sec.gov", "data.sec.gov")
    await client.fetch("https://www.sec.gov/a", rule)
    await client.fetch("https://www.sec.gov/b", rule)
    assert clock.slept == [5.0, 5.0]
    assert seen.count("https://www.sec.gov/robots.txt") == 1
    await client.fetch("https://data.sec.gov/c", rule)
    assert clock.slept == [5.0, 5.0, 1.0, 5.0]
    clock.now += 25 * 3600
    await client.fetch("https://www.sec.gov/d", rule)
    assert seen.count("https://www.sec.gov/robots.txt") == 2


async def test_redirect_target_is_checked_again() -> None:
    respond, seen = site(go=httpx.Response(302, headers={"location": "https://evil.test/x"}))
    with pytest.raises(PolicySkip, match="host_not_allowed"):
        await transport(respond, Clock()).fetch("https://example.org/go", policy())
    assert all("evil.test" not in url for url in seen)


async def test_rate_limit_is_honoured_then_gives_up() -> None:
    respond, seen = site(busy=httpx.Response(429, headers={"retry-after": "7"}))
    clock = Clock()
    with pytest.raises(PolicySkip, match="rate_limited"):
        await transport(respond, clock).fetch("https://example.org/busy", policy())
    assert seen.count("https://example.org/busy") == 3
    assert clock.slept.count(7.0) == 2


async def test_manual_mode_refuses_private_addresses() -> None:
    respond, seen = site()
    for address in ("127.0.0.1", "10.0.0.8", "169.254.169.254"):
        with pytest.raises(PolicyRejected):
            await transport(respond, Clock(), address).fetch("https://internal.test/a", None)
    with pytest.raises(PolicyRejected):
        await transport(respond, Clock()).fetch("https://user:pw@example.org/a", None)
    assert seen == []
    fetched = await transport(respond, Clock()).fetch("https://example.org/a", None)
    assert fetched.content == b"ok"


async def test_manual_mode_skips_unresolvable_hosts() -> None:
    respond, _ = site()
    client = transport(respond, Clock())

    def fails(host: str, port: int) -> list[Any]:
        raise OSError("no such host")

    client.resolve = fails
    with pytest.raises(PolicySkip, match="dns_error"):
        await client.fetch("https://nowhere.test/a", None)


@pytest.mark.parametrize(
    ("address", "netloc"),
    [("93.184.216.34", "93.184.216.34"), ("2606:4700::1111", "[2606:4700::1111]")],
)
async def test_manual_mode_connects_only_to_the_vetted_address(address: str, netloc: str) -> None:
    requests: list[httpx.Request] = []
    answers = [address]

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(404 if request.url.path == "/robots.txt" else 200, content=b"ok")

    def rebinding(host: str, port: int) -> list[Any]:
        answer = answers.pop() if answers else "127.0.0.1"
        return [(None, None, None, None, (answer, port))]

    client = transport(respond, Clock())
    client.resolve = rebinding
    fetched = await client.fetch("https://rebind.test/a", None)
    assert fetched.url == "https://rebind.test/a"
    assert [str(item.url) for item in requests] == [
        f"https://{netloc}/robots.txt",
        f"https://{netloc}/a",
    ]
    for item in requests:
        assert item.headers["host"] == "rebind.test"
        assert item.extensions["sni_hostname"] == "rebind.test"
        assert item.headers["connection"] == "close"


async def test_manual_mode_accepts_a_public_ipv6_literal() -> None:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(404 if request.url.path == "/robots.txt" else 200, content=b"ok")

    client = transport(respond, Clock(), "2606:4700::1111")
    fetched = await client.fetch("https://[2606:4700::1111]/a", None)
    assert fetched.content == b"ok"
    assert [str(item.url) for item in requests] == [
        "https://[2606:4700::1111]/robots.txt",
        "https://[2606:4700::1111]/a",
    ]
    assert {item.headers["host"] for item in requests} == {"[2606:4700::1111]"}
