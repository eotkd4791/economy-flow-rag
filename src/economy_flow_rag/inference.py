import asyncio
import hashlib
import json
import logging
import math
from collections import OrderedDict
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from economy_flow_rag.settings import Settings


EMBEDDING_ALIAS = "embeddinggemma-f470220f84b62351-search-v1-768"
RERANKING_ALIAS = "qwen3-reranker-22c9979ce4fbcdc5-v1"
RERANK_CACHE_SIZE = 4096

logger = logging.getLogger(__name__)


class InferenceError(Exception):
    pass


class InferenceTimeout(InferenceError):
    pass


class LocalInference:
    fingerprint = EMBEDDING_ALIAS

    def __init__(self, settings: "Settings", *, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self.client = client or httpx.AsyncClient(timeout=settings.http_timeout)
        self._owns_client = client is None
        key = settings.local_model_api_key.get_secret_value()
        self.headers = {"Authorization": f"Bearer {key}"} if key else {}
        self._rerank_scores: OrderedDict[bytes, float] = OrderedDict()

    async def _request(
        self, method: str, url: str, payload: dict[str, object] | None = None
    ) -> object:
        for attempt in range(self.settings.max_retries + 1):
            try:
                response = await self.client.request(
                    method,
                    url,
                    json=payload,
                    headers=self.headers,
                    timeout=self.settings.http_timeout,
                )
                if response.status_code in {429, 500, 502, 503, 504}:
                    if attempt < self.settings.max_retries:
                        await asyncio.sleep(0.2 * (2**attempt))
                        continue
                response.raise_for_status()
                return response.json()
            except httpx.TimeoutException as exc:
                if attempt == self.settings.max_retries:
                    raise InferenceTimeout("Local inference timed out") from exc
            except httpx.TransportError as exc:
                if attempt == self.settings.max_retries:
                    raise InferenceError("Local inference is unavailable") from exc
            except (httpx.HTTPStatusError, ValueError) as exc:
                raise InferenceError("Local inference returned an invalid response") from exc
            await asyncio.sleep(0.2 * (2**attempt))
        raise InferenceError("Local inference retry limit exceeded")

    @staticmethod
    def _text(text: str, maximum: int) -> None:
        if not isinstance(text, str) or not text.strip() or len(text) > maximum:
            raise InferenceError(f"Input must contain 1..{maximum} characters")

    async def _embed(self, texts: list[str]) -> list[list[float]]:
        result = await self._request(
            "POST",
            f"{self.settings.embedding_url.rstrip('/')}/v1/embeddings",
            {"model": EMBEDDING_ALIAS, "input": texts, "encoding_format": "float"},
        )
        if not isinstance(result, dict) or result.get("model") != EMBEDDING_ALIAS:
            raise InferenceError("Embedding model identity does not match the indexed model")
        rows = result.get("data")
        if not isinstance(rows, list) or len(rows) != len(texts):
            raise InferenceError("Embedding response count mismatch")
        vectors: dict[int, list[float]] = {}
        for row in rows:
            if not isinstance(row, dict):
                raise InferenceError("Invalid embedding result")
            index, values = row.get("index"), row.get("embedding")
            if type(index) is not int or index not in range(len(texts)) or index in vectors:
                raise InferenceError("Invalid embedding result index")
            if not isinstance(values, list) or len(values) != self.settings.embedding_dimension:
                raise InferenceError("Embedding dimension mismatch")
            if any(type(v) not in (int, float) or not math.isfinite(v) for v in values):
                raise InferenceError("Embedding values must be finite numbers")
            norm = math.sqrt(sum(float(v) ** 2 for v in values))
            if not math.isfinite(norm) or norm <= 0:
                raise InferenceError("Embedding norm must be finite and nonzero")
            vectors[index] = [float(v) / norm for v in values]
        return [vectors[index] for index in range(len(texts))]

    async def embed_documents(self, title: str, texts: list[str]) -> list[list[float]]:
        if not texts or len(texts) > 16:
            raise InferenceError("Embedding batch must contain 1..16 documents")
        title = title[:1000]
        self._text(title, 1000)
        for text in texts:
            self._text(text, 4000)
        return await self._embed([f"title: {title} | text: {text}" for text in texts])

    async def embed_query(self, text: str) -> list[float]:
        self._text(text, 2000)
        return (await self._embed([f"task: search result | query: {text}"]))[0]

    async def rerank(self, query: str, documents: list[str]) -> list[tuple[int, float]]:
        self._text(query, 2000)
        if not documents:
            return []
        if len(documents) > 20:
            raise InferenceError("Reranking accepts at most 20 documents")
        for document in documents:
            self._text(document, 4000)
        keys = [
            hashlib.sha256(json.dumps([query, document]).encode()).digest()
            for document in documents
        ]
        scores: dict[int, float] = {}
        missing: list[int] = []
        for index, key in enumerate(keys):
            if key in self._rerank_scores:
                self._rerank_scores.move_to_end(key)
                scores[index] = self._rerank_scores[key]
            else:
                missing.append(index)
        logger.info(
            "rerank_cache", extra={"hits": len(documents) - len(missing), "misses": len(missing)}
        )
        if missing:
            fresh = await self._rerank_uncached(query, [documents[index] for index in missing])
            for position, score in fresh.items():
                scores[missing[position]] = score
                self._rerank_scores[keys[missing[position]]] = score
        while len(self._rerank_scores) > RERANK_CACHE_SIZE:
            self._rerank_scores.popitem(last=False)
        return sorted(scores.items(), key=lambda item: (-item[1], item[0]))

    async def _rerank_uncached(self, query: str, documents: list[str]) -> dict[int, float]:
        result = await self._request(
            "POST",
            f"{self.settings.reranking_url.rstrip('/')}/reranking",
            {
                "model": RERANKING_ALIAS,
                "query": query,
                "documents": documents,
                "top_n": len(documents),
            },
        )
        if not isinstance(result, dict) or result.get("model") != RERANKING_ALIAS:
            raise InferenceError("Reranking model identity does not match the configured model")
        rows = result.get("results")
        if not isinstance(rows, list) or len(rows) != len(documents):
            raise InferenceError("Reranking response count mismatch")
        scores: dict[int, float] = {}
        for row in rows:
            if not isinstance(row, dict):
                raise InferenceError("Invalid reranking result")
            index, score = row.get("index"), row.get("relevance_score")
            if type(index) is not int or index not in range(len(documents)) or index in scores:
                raise InferenceError("Invalid reranking result index")
            if isinstance(score, bool) or not isinstance(score, (int, float)):
                raise InferenceError("Invalid reranking score")
            if not math.isfinite(score) or not 0 <= score <= 1:
                raise InferenceError("Invalid reranking score")
            scores[index] = float(score)
        return scores

    async def health(self) -> bool:
        try:
            async with asyncio.timeout(min(5.0, self.settings.http_timeout)):
                for url, alias in (
                    (self.settings.embedding_url, EMBEDDING_ALIAS),
                    (self.settings.reranking_url, RERANKING_ALIAS),
                ):
                    ready = await self._request("GET", f"{url.rstrip('/')}/health")
                    models = await self._request("GET", f"{url.rstrip('/')}/v1/models")
                    if not isinstance(ready, dict) or ready.get("status") != "ok":
                        return False
                    if not isinstance(models, dict) or not isinstance(models.get("data"), list):
                        return False
                    if alias not in [
                        model.get("id") for model in models["data"] if isinstance(model, dict)
                    ]:
                        return False
                return True
        except (InferenceError, TimeoutError):
            return False

    async def aclose(self) -> None:
        if self._owns_client:
            await self.client.aclose()
