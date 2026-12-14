"""Shared builders for economy tests."""

from datetime import UTC, date, datetime
from typing import Any

from economy_flow_rag.documents import DocumentInput, Section, body_of, sha256_hex


def document(text: str = "기준금리를 동결했다.", **changes: Any) -> DocumentInput:
    sections = [Section(locator="section 1", text=text)]
    values: dict[str, Any] = {
        "source_url": "https://www.bok.or.kr/portal/statement.do?id=1",
        "source_type": "central_bank",
        "provider": "bok",
        "language": "ko",
        "title": "통화정책방향",
        "publisher": "한국은행",
        "published_at": date(2026, 1, 15),
        "collected_at": datetime(2026, 1, 16, tzinfo=UTC),
        "content_sha256": sha256_hex(body_of(sections)),
        "raw_sha256": sha256_hex(text),
        "parser_version": "test-1",
        "sections": sections,
        "instruments": [],
    }
    values.update(changes)
    return DocumentInput(**values)


class FakeModels:
    """Deterministic local-inference stand-in; no network and no model."""

    def __init__(self, fingerprint: str = "test-model") -> None:
        self.fingerprint = fingerprint
        self.fails = False
        self.calls = 0
        self.titles: list[str] = []

    async def embed_documents(self, title: str, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        self.titles.append(title)
        if self.fails:
            raise RuntimeError("embedding server unavailable")
        return [[1.0] + [0.0] * 767 for _ in texts]

    async def embed_query(self, text: str) -> list[float]:
        return [1.0] + [0.0] * 767

    async def rerank(self, query: str, documents: list[str]) -> list[tuple[int, float]]:
        return [(index, 1.0 - index * 0.01) for index in range(len(documents))]
