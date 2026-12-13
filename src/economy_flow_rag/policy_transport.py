"""The only HTTP path used by collection: host, terms, robots, rate and size checks."""

import asyncio
import ipaddress
import logging
import socket
import time
from collections.abc import Awaitable, Callable
from typing import Any, NamedTuple
from urllib.parse import urljoin, urlsplit

import httpx

from economy_flow_rag.collection_policy import (
    PolicyRejected,
    PolicySkip,
    RobotsRules,
    SourcePolicy,
    is_blocked,
)

logger = logging.getLogger(__name__)
USER_AGENT = "economy-flow-rag-study/0.1"
MAX_BYTES = 20 * 1024 * 1024
ROBOTS_TTL = 24 * 3600


class Fetched(NamedTuple):
    url: str
    content: bytes
    content_type: str


class PolicyTransport:
    """One instance per collection run so rate limits and robots are shared by all sources."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        resolve: Callable[..., Any] = socket.getaddrinfo,
    ):
        self.client = client
        self.clock = clock
        self.sleep = sleep
        self.resolve = resolve
        self._last: dict[str, float] = {}
        self._robots: dict[tuple[str, str], tuple[float, RobotsRules]] = {}

    async def fetch(
        self,
        url: str,
        policy: SourcePolicy | None,
        *,
        user_agent: str = USER_AGENT,
        secrets: tuple[str, ...] = (),
    ) -> Fetched:
        """Fetch one URL; `policy=None` is the manual single-link mode for a public host."""
        for _ in range(5):
            try:
                address = await self._check_target(url, policy)
                rules = await self._robots_for(url, policy, user_agent, address)
                if not rules.allowed(url):
                    raise PolicySkip("robots_denied")
                response = await self._get(url, policy, user_agent, rules.crawl_delay, address)
            except PolicySkip as skip:
                self._log(url, skip.reason, secrets)
                raise
            if response.is_redirect:
                url = urljoin(url, response.headers["location"])
                continue
            if response.status_code in (401, 403):
                raise PolicySkip("access_denied")
            if response.status_code >= 400:
                raise PolicySkip(f"http_{response.status_code}")
            return Fetched(url, response.content, response.headers.get("content-type", ""))
        raise PolicySkip("too_many_redirects")

    async def authorize(self, url: str, policy: SourcePolicy) -> None:
        """Gate a library that sends its own requests: same checks and spacing, no download."""
        try:
            await self._check_target(url, policy)
            if policy.robots == "ignore":
                rules = RobotsRules("", USER_AGENT)
            else:
                rules = await self._robots_for(url, policy, USER_AGENT)
            if not rules.allowed(url):
                raise PolicySkip("robots_denied")
        except PolicySkip as skip:
            self._log(url, skip.reason, ())
            raise
        await self._wait(urlsplit(url).hostname or "", max(policy.min_interval, rules.crawl_delay))

    async def _wait(self, host: str, interval: float) -> None:
        group = "sec.gov" if host == "sec.gov" or host.endswith(".sec.gov") else host
        if group in self._last:
            wait = self._last[group] + interval - self.clock()
            if wait > 0:
                await self.sleep(wait)
        self._last[group] = self.clock()

    async def _check_target(self, url: str, policy: SourcePolicy | None) -> str | None:
        """For a manual link, return the one vetted public address to connect to."""
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            raise PolicyRejected("Only credential-free HTTPS URLs can be fetched")
        if parts.port not in (None, 443):
            raise PolicyRejected("Only the default HTTPS port can be fetched")
        host = parts.hostname.lower()
        if policy is None:
            try:
                addresses = await asyncio.to_thread(self.resolve, host, 443)
            except OSError:
                raise PolicySkip("dns_error") from None
            found = [item[4][0] for item in addresses]
            if not found or not all(_is_public(item) for item in found):
                raise PolicyRejected("URL does not resolve to a public address")
            return min(found, key=lambda item: ":" in item)
        if is_blocked(host):
            raise PolicyRejected("Blocked domains support manual single links only")
        if host not in policy.allowed_hosts:
            raise PolicySkip("host_not_allowed")
        if policy.terms != "allowed":
            raise PolicySkip("policy_unverified")
        return None

    async def _robots_for(
        self, url: str, policy: SourcePolicy | None, user_agent: str, address: str | None = None
    ) -> RobotsRules:
        host = urlsplit(url).hostname or ""
        cached = self._robots.get((host, user_agent))
        if cached and self.clock() - cached[0] < ROBOTS_TTL:
            return cached[1]
        netloc = urlsplit(url).netloc
        robots_url = f"https://{netloc}/robots.txt"
        response = await self._get(robots_url, policy, user_agent, 0, address)
        for _ in range(5):
            if not response.is_redirect:
                break
            robots_url = urljoin(robots_url, response.headers["location"])
            if not robots_url.startswith(f"https://{netloc}/"):
                break
            response = await self._get(robots_url, policy, user_agent, 0, address)
        if 400 <= response.status_code < 500 and response.status_code not in (401, 403):
            rules = RobotsRules("", user_agent)
        elif response.status_code == 200:
            rules = RobotsRules(response.text, user_agent)
        else:
            raise PolicySkip("robots_unavailable")
        self._robots[(host, user_agent)] = (self.clock(), rules)
        return rules

    async def _get(
        self,
        url: str,
        policy: SourcePolicy | None,
        user_agent: str,
        crawl_delay: float,
        address: str | None,
    ) -> httpx.Response:
        host = urlsplit(url).hostname or ""
        interval = max(policy.min_interval if policy else 1.0, crawl_delay)
        for attempt in range(3):
            await self._wait(host, interval)
            response = await self._send(url, user_agent, address)
            if response.status_code != 429:
                return response
            retry_after = response.headers.get("retry-after", "")
            delay = float(retry_after) if retry_after.isdigit() else interval * 2**attempt
            if attempt == 2 or delay > 60:
                break
            await self.sleep(delay)
        raise PolicySkip("rate_limited")

    async def _send(self, url: str, user_agent: str, address: str | None) -> httpx.Response:
        """With `address`, connect there while keeping the name for Host and TLS."""
        target = httpx.URL(url)
        headers = {"User-Agent": user_agent}
        extensions: dict[str, str] = {}
        if address:
            name = target.raw_host.decode("ascii")
            headers |= {"Host": f"[{name}]" if ":" in name else name, "Connection": "close"}
            extensions["sni_hostname"] = name
            target = target.copy_with(host=address)
        try:
            async with self.client.stream(
                "GET", target, headers=headers, extensions=extensions, follow_redirects=False
            ) as response:
                parts: list[bytes] = []
                size = 0
                async for part in response.aiter_bytes():
                    size += len(part)
                    if size > MAX_BYTES:
                        raise PolicySkip("too_large")
                    parts.append(part)
        except httpx.HTTPError:
            raise PolicySkip("transport_error") from None
        headers = {
            name: value
            for name, value in response.headers.items()
            if name.lower() not in ("content-encoding", "content-length", "transfer-encoding")
        }
        return httpx.Response(response.status_code, headers=headers, content=b"".join(parts))

    def _log(self, url: str, reason: str, secrets: tuple[str, ...]) -> None:
        parts = urlsplit(url)
        path = parts.path
        for secret in secrets:
            if secret:
                path = path.replace(secret, "***")
        logger.warning("collection skip reason=%s url=https://%s%s", reason, parts.hostname, path)


def _is_public(address: str) -> bool:
    return ipaddress.ip_address(address.split("%")[0]).is_global
