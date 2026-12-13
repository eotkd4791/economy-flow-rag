"""Who may be fetched automatically, and what robots.txt allows."""

import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

BLOCKED_DOMAINS = (
    "x.com",
    "threads.net",
    "threads.com",
    "tossinvest.com",
    "blog.naver.com",
    "seekingalpha.com",
)


class PolicySkip(Exception):
    """A source was not fetched; `reason` goes into the run summary."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class PolicyRejected(ValueError):
    """A configuration or URL that must never be fetched automatically."""


def is_blocked(host: str) -> bool:
    host = host.lower().rstrip(".")
    return any(host == domain or host.endswith("." + domain) for domain in BLOCKED_DOMAINS)


class SourcePolicy(BaseModel):
    """`terms` stays "unverified" until a person has reviewed the site's terms of use.

    `robots="ignore"` is a recorded exception (ADR 0004) honoured only by the library gate.
    """

    model_config = ConfigDict(extra="forbid")
    allowed_hosts: list[str] = Field(min_length=1)
    terms: Literal["allowed", "unverified"] = "unverified"
    robots: Literal["obey", "ignore"] = "obey"
    min_interval: float = Field(default=1.0, ge=1.0)

    @field_validator("allowed_hosts")
    @classmethod
    def automatic_hosts(cls, value: list[str]) -> list[str]:
        if any(is_blocked(host) for host in value):
            raise PolicyRejected("Blocked domains support manual single links only")
        return [host.lower() for host in value]


class RobotsRules:
    """Longest-match robots.txt rules with `*` and `$`, which urllib.robotparser ignores."""

    def __init__(self, text: str, agent: str):
        groups: dict[str, list[tuple[str, str]]] = {}
        names: list[str] = []
        previous_was_agent = False
        for line in text.splitlines():
            field, separator, value = line.split("#", 1)[0].partition(":")
            field, value = field.strip().lower(), value.strip()
            if not separator:
                continue
            if field == "user-agent":
                if not previous_was_agent:
                    names = []
                names.append(value.lower())
                groups.setdefault(value.lower(), [])
                previous_was_agent = True
                continue
            previous_was_agent = False
            for name in names:
                groups[name].append((field, value))
        token = agent.split("/")[0].split()[0].lower()
        self.rules = groups[token] if token in groups else groups.get("*", [])

    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        matches = [
            (len(path), field == "allow")
            for field, path in self.rules
            if field in ("allow", "disallow") and path and _matches(path, target)
        ]
        return max(matches)[1] if matches else True

    @property
    def crawl_delay(self) -> float:
        for field, value in self.rules:
            if field == "crawl-delay" and re.fullmatch(r"\d+(\.\d+)?", value):
                return float(value)
        return 0.0


def _matches(rule: str, target: str) -> bool:
    anchored = rule.endswith("$")
    pattern = ".*".join(re.escape(part) for part in rule.removesuffix("$").split("*"))
    return re.match(pattern + ("$" if anchored else ""), target) is not None
