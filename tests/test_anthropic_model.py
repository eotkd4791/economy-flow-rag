import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx2
import pytest
from anthropic import (
    AnthropicError,
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncAnthropic,
    AuthenticationError,
    CredentialsError,
    RateLimitError,
)
from anthropic.types import Message

from economy_flow_rag.anthropic_model import THINKING_HEADROOM, AnthropicModel
from economy_flow_rag.generation import (
    GenerationError,
    GenerationQuota,
    GenerationRejected,
    GenerationTimeout,
)
from economy_flow_rag.generation_factory import build_generator, generation_key_error
from economy_flow_rag.models import ResolvedQuestion
from economy_flow_rag.scenario_evaluation import metered
from economy_flow_rag.settings import Settings

ANSWER = ResolvedQuestion(query="삼성전자 영업이익")
REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def status_error(kind: type[APIStatusError], status: int) -> APIStatusError:
    return kind("no", response=httpx2.Response(status, request=REQUEST), body=None)


def message_body(stop_reason: str, content: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": "msg_x",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 3, "output_tokens": 5},
    }


def text_block(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def reply(stop_reason: str = "end_turn", text: str | None = None) -> Message:
    text = ANSWER.model_dump_json() if text is None else text
    return Message.model_validate(message_body(stop_reason, [text_block(text)]))


class FakeMessages:
    def __init__(self, outcomes: list[object]):
        self.outcomes = outcomes
        self.requests: list[dict[str, Any]] = []

    async def create(self, **request: Any) -> Message:
        self.requests.append(request)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        assert isinstance(outcome, Message)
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
    assert request["output_config"]["effort"] == "medium"
    assert request["output_config"]["format"]["type"] == "json_schema"
    assert request["max_tokens"] == 600 + THINKING_HEADROOM
    assert request["system"] == "system"
    assert request["messages"] == [{"role": "user", "content": "content"}]
    assert not {"temperature", "top_p", "top_k"} & request.keys()


async def test_default_effort_is_low(monkeypatch: pytest.MonkeyPatch) -> None:
    model, messages = adapter([reply()], monkeypatch)
    await model.structured("s", "c", ResolvedQuestion, 10)
    assert messages.requests[0]["output_config"]["effort"] == "low"


async def test_the_meter_counts_the_real_adapters_call_log(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model, _ = adapter([reply()], monkeypatch)
    with metered() as meter:
        await model.structured("s", "c", ResolvedQuestion, 10)
        assert meter.take() == {"calls": 1, "input_tokens": 3, "output_tokens": 5}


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


@pytest.mark.parametrize("status", [408, 409])
async def test_408_and_409_are_retried(status: int, monkeypatch: pytest.MonkeyPatch) -> None:
    model, messages = adapter(
        [status_error(APIStatusError, status), reply()], monkeypatch, max_retries=1
    )
    assert await model.structured("s", "c", ResolvedQuestion, 10) == ANSWER
    assert len(messages.requests) == 2


async def test_a_400_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    model, _ = adapter([status_error(APIStatusError, 400)], monkeypatch)
    with pytest.raises(GenerationRejected):
        await model.structured("s", "c", ResolvedQuestion, 10)


async def test_missing_text_block_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    empty = Message.model_validate(message_body("end_turn", []))
    model, _ = adapter([empty], monkeypatch)
    with pytest.raises(GenerationError):
        await model.structured("s", "c", ResolvedQuestion, 10)


async def wire_call(
    body: dict[str, Any], captured: list[dict[str, Any]] | None = None
) -> ResolvedQuestion:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if captured is not None:
            captured.append(json.loads(request.content))
        return httpx2.Response(200, json=body)

    model = AnthropicModel(Settings(max_retries=0))
    assert model.client is not None
    await model.client.close()
    model.client = AsyncAnthropic(
        api_key="fake",
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    )
    try:
        return await model.structured("s", "c", ResolvedQuestion, 10)
    finally:
        await model.aclose()


async def test_wire_refusal_with_text_is_rejected() -> None:
    body = message_body("refusal", [text_block("I can't help with that.")])
    with pytest.raises(GenerationRejected):
        await wire_call(body)


async def test_wire_empty_refusal_is_rejected() -> None:
    with pytest.raises(GenerationRejected):
        await wire_call(message_body("refusal", []))


async def test_wire_max_tokens_partial_json_is_an_error() -> None:
    body = message_body("max_tokens", [text_block('{"query": "삼성')])
    with pytest.raises(GenerationError) as raised:
        await wire_call(body)
    assert type(raised.value) is GenerationError


async def test_wire_invalid_output_is_an_error() -> None:
    body = message_body("end_turn", [text_block(json.dumps({"query": "x" * 2001}))])
    with pytest.raises(GenerationError) as raised:
        await wire_call(body)
    assert type(raised.value) is GenerationError


async def test_wire_success_skips_a_leading_thinking_block_and_sends_the_contract() -> None:
    thinking = {"type": "thinking", "thinking": "t", "signature": "s"}
    body = message_body("end_turn", [thinking, text_block(ANSWER.model_dump_json())])
    sent: list[dict[str, Any]] = []
    assert await wire_call(body, sent) == ANSWER
    request = sent[0]
    assert request["thinking"] == {"type": "adaptive"}
    assert request["output_config"]["effort"] == "low"
    assert request["output_config"]["format"]["type"] == "json_schema"
    assert request["output_config"]["format"]["schema"]["properties"]["query"]
    assert not {"temperature", "top_p", "top_k"} & request.keys()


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
    for name in [name for name in os.environ if name.startswith("ANTHROPIC_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("HOME", str(tmp_path))


async def test_missing_credentials_are_rejected_at_call_time(no_credentials: None) -> None:
    model = AnthropicModel(Settings(max_retries=0))
    assert model.client is not None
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
    model = AnthropicModel(Settings())
    with pytest.raises(GenerationRejected):
        await model.structured("s", "c", ResolvedQuestion, 10)
    await model.aclose()


async def test_the_sdk_auth_type_error_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    sdk_message = '"Could not resolve authentication method. Expected one of api_key"'
    model, _ = adapter([TypeError(sdk_message)], monkeypatch)
    with pytest.raises(GenerationRejected):
        await model.structured("s", "c", ResolvedQuestion, 10)


async def test_an_unrelated_type_error_is_not_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    model, _ = adapter([TypeError("boom")], monkeypatch)
    with pytest.raises(TypeError):
        await model.structured("s", "c", ResolvedQuestion, 10)


async def test_an_unknown_sdk_error_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    model, _ = adapter([AnthropicError("odd")], monkeypatch)
    with pytest.raises(GenerationRejected):
        await model.structured("s", "c", ResolvedQuestion, 10)
