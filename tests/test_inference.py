import asyncio
import json
import math

import httpx
import pytest
from pydantic import SecretStr

from economy_flow_rag.api_http import JsonFormatter
from economy_flow_rag.inference import (
    EMBEDDING_ALIAS,
    RERANKING_ALIAS,
    InferenceError,
    InferenceTimeout,
    LocalInference,
)
from economy_flow_rag.settings import Settings


@pytest.mark.asyncio
async def test_embeddings_use_asymmetric_prefixes_and_normalize():
    requests = []

    def handle(request):
        payload = json.loads(request.content)
        requests.append(payload)
        return httpx.Response(
            200,
            json={
                "model": EMBEDDING_ALIAS,
                "data": [
                    {"index": i, "embedding": [3.0, 4.0] + [0.0] * 766}
                    for i in range(len(payload["input"]))
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        inference = LocalInference(Settings(), client=client)
        document = (await inference.embed_documents("반도체 보고서", ["삼성전자 실적"]))[0]
        await inference.embed_query("실적 개선 이유")
        await inference.embed_documents("가" * 1500, ["본문"])
    assert requests[0]["input"] == ["title: 반도체 보고서 | text: 삼성전자 실적"]
    assert requests[1]["input"] == ["task: search result | query: 실적 개선 이유"]
    assert requests[2]["input"] == [f"title: {'가' * 1000} | text: 본문"]
    assert document[:2] == [0.6, 0.8]
    assert math.isclose(sum(v * v for v in document), 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("vector", [[0.0] * 768, [1.0] * 3, [float("nan")] * 768])
async def test_invalid_embeddings_are_rejected(vector):
    def handle(request):
        return httpx.Response(
            200,
            text=json.dumps(
                {"model": EMBEDDING_ALIAS, "data": [{"index": 0, "embedding": vector}]}
            ),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(InferenceError):
            await LocalInference(Settings(), client=client).embed_query("질문")


@pytest.mark.asyncio
async def test_wrong_model_is_rejected():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                json={"model": "different-model", "data": [{"index": 0, "embedding": [1.0] * 768}]},
            )
        )
    ) as client:
        with pytest.raises(InferenceError, match="model identity"):
            await LocalInference(Settings(), client=client).embed_query("질문")


@pytest.mark.asyncio
async def test_reranking_preserves_original_indices_and_sorts():
    def handle(request):
        assert json.loads(request.content)["documents"] == ["관련", "무관"]
        return httpx.Response(
            200,
            json={
                "model": RERANKING_ALIAS,
                "results": [
                    {"index": 1, "relevance_score": 0.1},
                    {"index": 0, "relevance_score": 0.9},
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        assert await LocalInference(Settings(), client=client).rerank("질문", ["관련", "무관"]) == [
            (0, 0.9),
            (1, 0.1),
        ]


@pytest.mark.asyncio
async def test_rerank_scores_are_cached_per_query_and_document(caplog):
    caplog.set_level("INFO")
    sent = []
    scores = {"a": 0.2, "b": 0.7, "c": 0.5}

    def handle(request):
        documents = json.loads(request.content)["documents"]
        sent.append(documents)
        return httpx.Response(
            200,
            json={
                "model": RERANKING_ALIAS,
                "results": [
                    {"index": index, "relevance_score": scores[text]}
                    for index, text in enumerate(documents)
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        inference = LocalInference(Settings(), client=client)
        assert await inference.rerank("질문", ["a", "b"]) == [(1, 0.7), (0, 0.2)]
        assert await inference.rerank("질문", ["c", "a", "b"]) == [(2, 0.7), (0, 0.5), (1, 0.2)]
        assert await inference.rerank("질문", ["b", "a"]) == [(0, 0.7), (1, 0.2)]
        await inference.rerank("다른 질문", ["a"])
    assert sent == [["a", "b"], ["c"], ["a"]]
    logged = [
        json.loads(JsonFormatter().format(record))
        for record in caplog.records
        if record.msg == "rerank_cache"
    ]
    assert [(row["hits"], row["misses"]) for row in logged] == [(0, 2), (2, 1), (2, 0), (0, 1)]


@pytest.mark.asyncio
async def test_rerank_cache_evicts_the_least_recently_used_pair(monkeypatch):
    monkeypatch.setattr("economy_flow_rag.inference.RERANK_CACHE_SIZE", 2)
    sent = []

    def handle(request):
        documents = json.loads(request.content)["documents"]
        sent.extend(documents)
        return httpx.Response(
            200,
            json={
                "model": RERANKING_ALIAS,
                "results": [
                    {"index": index, "relevance_score": 0.5} for index in range(len(documents))
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        inference = LocalInference(Settings(), client=client)
        for documents in (["a"], ["b"], ["a"], ["c"], ["a"], ["b"]):
            await inference.rerank("질문", documents)
    assert sent == ["a", "b", "c", "b"]


@pytest.mark.asyncio
async def test_a_hit_evicted_by_a_concurrent_rerank_still_scores(monkeypatch):
    monkeypatch.setattr("economy_flow_rag.inference.RERANK_CACHE_SIZE", 1)
    other_done = asyncio.Event()

    async def handle(request):
        documents = json.loads(request.content)["documents"]
        if documents == ["x"]:
            await other_done.wait()
        return httpx.Response(
            200,
            json={
                "model": RERANKING_ALIAS,
                "results": [
                    {"index": index, "relevance_score": 0.5} for index in range(len(documents))
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        inference = LocalInference(Settings(), client=client)
        await inference.rerank("질문", ["a"])

        async def other():
            await inference.rerank("질문", ["y"])
            other_done.set()

        first, _ = await asyncio.gather(inference.rerank("질문", ["a", "x"]), other())
    assert first == [(0, 0.5), (1, 0.5)]


@pytest.mark.asyncio
async def test_failed_reranking_is_not_cached():
    responses = [
        {"model": RERANKING_ALIAS, "results": [{"index": 0, "relevance_score": 2.0}]},
        {"model": RERANKING_ALIAS, "results": [{"index": 0, "relevance_score": 0.4}]},
    ]
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=responses.pop(0)))
    ) as client:
        inference = LocalInference(Settings(), client=client)
        with pytest.raises(InferenceError):
            await inference.rerank("질문", ["관련"])
        assert await inference.rerank("질문", ["관련"]) == [(0, 0.4)]


@pytest.mark.asyncio
async def test_duplicate_rerank_indices_are_rejected():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                json={
                    "model": RERANKING_ALIAS,
                    "results": [{"index": 0, "relevance_score": 0.9}] * 2,
                },
            )
        )
    ) as client:
        with pytest.raises(InferenceError):
            await LocalInference(Settings(), client=client).rerank("질문", ["관련", "무관"])


@pytest.mark.asyncio
async def test_timeout_retries_are_bounded():
    calls = 0

    def handle(request):
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("timed out", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(InferenceTimeout):
            await LocalInference(Settings(), client=client).embed_query("질문")
    assert calls == 3


@pytest.mark.asyncio
async def test_auth_failure_is_not_retried():
    calls = 0

    def handle(request):
        nonlocal calls
        calls += 1
        assert request.headers["Authorization"] == "Bearer local-secret"
        return httpx.Response(401)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        settings = Settings(local_model_api_key=SecretStr("local-secret"))
        with pytest.raises(InferenceError):
            await LocalInference(settings, client=client).embed_query("질문")
    assert calls == 1
