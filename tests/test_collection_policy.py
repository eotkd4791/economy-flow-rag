from pathlib import Path

import pytest
from pydantic import ValidationError

from economy_flow_rag.collection_policy import RobotsRules, SourcePolicy, is_blocked

ROBOTS = (Path(__file__).parent / "fixtures/economy/policy/robots.txt").read_text()


def test_robots_longest_match_and_wildcards() -> None:
    rules = RobotsRules(ROBOTS, "economy-flow-rag-study/0.1")
    assert rules.allowed("https://example.org/public")
    assert not rules.allowed("https://example.org/private/a")
    assert rules.allowed("https://example.org/private/press/a")
    assert not rules.allowed("https://example.org/page?session=1")
    assert rules.crawl_delay == 3
    assert not RobotsRules(ROBOTS, "otherbot/1").allowed("https://example.org/public")


@pytest.mark.parametrize(
    ("host", "blocked"),
    [
        ("x.com", True),
        ("api.x.com", True),
        ("m.blog.naver.com", True),
        ("seekingalpha.com", True),
        ("threads.net", True),
        ("tossinvest.com", True),
        ("naver.com", False),
        ("x.com.evil.test", False),
        ("fox.com", False),
    ],
)
def test_blocked_domains(host: str, blocked: bool) -> None:
    assert is_blocked(host) is blocked


def test_blocked_domain_cannot_be_registered_for_automatic_collection() -> None:
    with pytest.raises(ValidationError, match="manual"):
        SourcePolicy(allowed_hosts=["www.x.com"], terms="allowed")


def test_only_an_exact_nonempty_agent_group_overrides_the_wildcard() -> None:
    for name in ("", "rag", "stock"):
        text = f"User-agent: *\nDisallow: /\n\nUser-agent: {name}\nAllow: /\n"
        assert not RobotsRules(text, "economy-flow-rag-study/0.1").allowed("https://example.org/a")
    named = "User-agent: *\nDisallow: /\n\nUser-agent: Economy-Flow-RAG-Study\nAllow: /\n"
    assert RobotsRules(named, "economy-flow-rag-study/0.1").allowed("https://example.org/a")
