import json

import httpx
import pytest
from google import genai
from google.genai import types
from pydantic import SecretStr

from economy_flow_rag.gemini import (
    Gemini,
    GenerationError,
    GenerationQuota,
    GenerationRejected,
)
from economy_flow_rag.models import ResolvedQuestion
from economy_flow_rag.settings import Settings


async def test_native_json_schema_reaches_api_without_proto_conversion() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        config = body["generationConfig"]
        assert "responseJsonSchema" in config
        assert "responseSchema" not in config
        assert config["responseJsonSchema"]["additionalProperties"] is False
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [{"text": '{"query":"삼성전자 영업이익"}'}],
                        },
                        "finishReason": "STOP",
                    }
                ]
            },
        )

    settings = Settings(gemini_api_key=SecretStr("test-only"), max_retries=0)
    gateway = Gemini(settings)
    await gateway.aclose()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        gateway.client = genai.Client(
            api_key="test-only",
            http_options=types.HttpOptions(
                httpx_async_client=client, retry_options=types.HttpRetryOptions(attempts=1)
            ),
        )
        try:
            result = await gateway.resolve("그 이유는?", [{"role": "user", "content": "삼성전자"}])
            assert result == ResolvedQuestion(query="삼성전자 영업이익").query
        finally:
            await gateway.aclose()


async def test_quote_is_resolved_from_original_text_instead_of_generated_copy() -> None:
    from datetime import date

    from economy_flow_rag.models import Preferences
    from economy_flow_rag.retrieval import Evidence

    def handle(request: httpx.Request) -> httpx.Response:
        text = json.dumps(
            {
                "status": "answered",
                "answer": "영업이익 전망입니다.",
                "citations": [{"chunk_id": "source", "quote_index": 0}],
            }
        )
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {"role": "model", "parts": [{"text": text}]},
                        "finishReason": "STOP",
                    }
                ]
            },
        )

    settings = Settings(gemini_api_key=SecretStr("test-only"), max_retries=0)
    gateway = Gemini(settings)
    await gateway.aclose()
    source = Evidence(
        chunk_id="source",
        report_id="report",
        title="리포트",
        company_code="005930",
        publisher="예시기관",
        published_at=date(2026, 1, 30),
        page=1,
        source_url="https://example.org/sample.pdf",
        content="2026년 영업이익은\n168조원으로 전망한다.",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        gateway.client = genai.Client(
            api_key="test-only",
            http_options=types.HttpOptions(
                httpx_async_client=client, retry_options=types.HttpRetryOptions(attempts=1)
            ),
        )
        try:
            result = await gateway.answer("전망은?", [source], Preferences())
            assert result.citations[0].quote == "2026년 영업이익은 168조원으로 전망한다."
            assert result.citations[0].chunk_id == "source"
        finally:
            await gateway.aclose()


@pytest.mark.parametrize(
    ("status", "expected"),
    [(429, GenerationQuota), (503, GenerationError), (403, GenerationRejected)],
)
async def test_only_429_is_quota_and_a_403_is_rejection(
    status: int, expected: type[GenerationError]
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": {"code": status, "message": "no"}})

    gateway = Gemini(Settings(gemini_api_key=SecretStr("test-only"), max_retries=0))
    await gateway.aclose()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        gateway.client = genai.Client(
            api_key="test-only",
            http_options=types.HttpOptions(
                httpx_async_client=client, retry_options=types.HttpRetryOptions(attempts=1)
            ),
        )
        try:
            with pytest.raises(GenerationError) as raised:
                await gateway.resolve("그 이유는?", [{"role": "user", "content": "삼성전자"}])
            assert type(raised.value) is expected
        finally:
            await gateway.aclose()


async def test_missing_key_is_a_rejection() -> None:
    gateway = Gemini(Settings(gemini_api_key=SecretStr("")))
    try:
        with pytest.raises(GenerationRejected):
            await gateway.resolve("그 이유는?", [{"role": "user", "content": "삼성전자"}])
    finally:
        await gateway.aclose()
