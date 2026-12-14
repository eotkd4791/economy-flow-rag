from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx2
import pytest
from anthropic import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AnthropicError,
    AsyncAnthropic,
    AuthenticationError,
    CredentialsError,
    RateLimitError,
)

from economy_flow_rag.anthropic_model import THINKING_HEADROOM, AnthropicModel
from economy_flow_rag.generation import (
    GenerationError,
    GenerationQuota,
    GenerationRejected,
    GenerationTimeout,
)
from economy_flow_rag.generation_factory import build_generator, generation_key_error
from economy_flow_rag.models import ResolvedQuestion
from economy_flow_rag.settings import Settings

ANSWER = ResolvedQuestion(query="삼성전자 영업이익")
REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def status_error(kind: type[APIStatusError], status: int) -> APIStatusError:
    return kind("no", response=httpx2.Response(status, request=REQUEST), body=None)


def reply(
    parsed: ResolvedQuestion | None = ANSWER,
    stop_reason: str = "end_turn",
) -> SimpleNamespace:
    return SimpleNamespace(
        parsed_output=parsed,
        stop_reason=stop_reason,
        usage=SimpleNamespace(input_tokens=3, output_tokens=5),
    )


class FakeMessages:
    def __init__(self, outcomes: list[object]):
        self.outcomes = outcomes
        self.requests: list[dict[str, Any]] = []

    async def parse(self, **request: Any) -> SimpleNamespace:
        self.requests.append(request)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        assert isinstance(outcome, SimpleNamespace)
        return outcome


def adapter(
    outcomes: list[object], monkeypatch: pytest.MonkeyPatch, **settings: Any
) -> tuple[AnthropicModel, FakeMessages]:
    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr("economy_flow_rag.anthropic_model.asyncio.sleep", no_sleep)
    model = AnthropicModel(Settings(**settings))
    messages = FakeMessages(outcomes)
    model.client = cast(AsyncAnthropic, SimpleNamespace(messages=messages))
    return model, messages


async def test_success_sends_adaptive_thinking_effort_and_no_temperature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model, messages = adapter([reply()], monkeypatch, anthropic_effort="medium")
    result = await model.structured("system", "content", ResolvedQuestion, 600)
    assert result == ResolvedQuestion(query="삼성전자 영업이익")
    request = messages.requests[0]
    assert request["model"] == "claude-haiku-5-5"
    assert request["thinking"] == {"type": "adaptive"}
    assert request["output_config"] == {"effort": "medium"}
    assert request["output_format"] is ResolvedQuestion
    assert request["max_tokens"] == 600 + THINKING_HEADROOM
    assert request["system"] == "system"
    assert request["messages"] == [{"role": "user", "content": "content"}]
    assert not {"temperature", "top_p", "top_k"} & request.keys()


async def test_default_effort_is_low(monkeypatch: pytest.MonkeyPatch) -> None:
    model, messages = adapter([reply()], monkeypatch)
    await model.structured("s", "c", ResolvedQuestion, 10)
    assert messages.requests[0]["output_config"] == {"effort": "low"}


async def test_a_retryable_failure_is_retried_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model, messages = adapter(
        [status_error(RateLimitError, 429), status_error(APIStatusError, 503), reply()],
        monkeypatch,
        max_retries=2,
    )
    assert await model.structured("s", "c", ResolvedQuestion, 10) == ResolvedQuestion(
        query="삼성전자 영업이익"
    )
    assert len(messages.requests) == 3


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        (status_error(RateLimitError, 429), GenerationQuota),
        (status_error(APIStatusError, 529), GenerationError),
        (APITimeoutError(REQUEST), GenerationTimeout),
        (APIConnectionError(request=REQUEST), GenerationError),
    ],
)
async def test_exhausted_retries_map_to_the_error_type(
    outcome: APIStatusError | APIConnectionError,
    expected: type[GenerationError],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model, messages = adapter([outcome, outcome, outcome], monkeypatch, max_retries=2)
    with pytest.raises(GenerationError) as raised:
        await model.structured("s", "c", ResolvedQuestion, 10)
    assert type(raised.value) is expected
    assert len(messages.requests) == 3


async def test_authentication_failure_is_rejected_without_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model, messages = adapter([status_error(AuthenticationError, 401)], monkeypatch)
    with pytest.raises(GenerationRejected):
        await model.structured("s", "c", ResolvedQuestion, 10)
    assert len(messages.requests) == 1


async def test_a_400_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    model, _ = adapter([status_error(APIStatusError, 400)], monkeypatch)
    with pytest.raises(GenerationRejected):
        await model.structured("s", "c", ResolvedQuestion, 10)


async def test_refusal_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    model, _ = adapter([reply(parsed=None, stop_reason="refusal")], monkeypatch)
    with pytest.raises(GenerationRejected):
        await model.structured("s", "c", ResolvedQuestion, 10)


async def test_max_tokens_stop_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    model, _ = adapter([reply(stop_reason="max_tokens")], monkeypatch)
    with pytest.raises(GenerationError) as raised:
        await model.structured("s", "c", ResolvedQuestion, 10)
    assert type(raised.value) is GenerationError


async def test_missing_parsed_output_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    model, _ = adapter([reply(parsed=None)], monkeypatch)
    with pytest.raises(GenerationError):
        await model.structured("s", "c", ResolvedQuestion, 10)


async def test_factory_builds_the_anthropic_adapter_without_a_key_check() -> None:
    settings = Settings(generation_provider="anthropic")
    assert generation_key_error(settings) is None
    generator = build_generator(settings)
    try:
        assert isinstance(generator.model, AnthropicModel)
    finally:
        await generator.aclose()


@pytest.fixture
def no_credentials(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "missing"))


async def test_missing_credentials_are_rejected_at_call_time(no_credentials: None) -> None:
    model = AnthropicModel(Settings(_env_file=None, max_retries=0))
    try:
        with pytest.raises(GenerationRejected):
            await model.structured("s", "c", ResolvedQuestion, 10)
    finally:
        await model.aclose()


async def test_missing_credentials_do_not_break_construction(
    no_credentials: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: object, **__: object) -> None:
        raise CredentialsError("no profile")

    monkeypatch.setattr("economy_flow_rag.anthropic_model.anthropic.AsyncAnthropic", refuse)
    model = AnthropicModel(Settings(_env_file=None))
    with pytest.raises(GenerationRejected):
        await model.structured("s", "c", ResolvedQuestion, 10)
    await model.aclose()


async def test_an_unrelated_type_error_is_not_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    model, _ = adapter([TypeError("boom")], monkeypatch)
    with pytest.raises(TypeError):
        await model.structured("s", "c", ResolvedQuestion, 10)


async def test_an_unknown_sdk_error_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    model, _ = adapter([AnthropicError("odd")], monkeypatch)
    with pytest.raises(GenerationRejected):
        await model.structured("s", "c", ResolvedQuestion, 10)
