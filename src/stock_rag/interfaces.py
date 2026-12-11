from collections.abc import Awaitable, Callable
from typing import Protocol

from stock_rag.domain import Evidence, HistoryMessage
from stock_rag.issue_returns import MarketMove
from stock_rag.models import AnswerDraft, MessageInput, Preferences


class QuestionResolver(Protocol):
    async def resolve(self, question: str, history: list[HistoryMessage]) -> str: ...


class AnswerGenerator(Protocol):
    async def answer(
        self,
        question: str,
        evidence: list[Evidence],
        preferences: Preferences,
        repair: bool = False,
    ) -> AnswerDraft: ...


class Generator(QuestionResolver, AnswerGenerator, Protocol): ...


Retriever = Callable[[str, MessageInput], Awaitable[list[Evidence]]]


MarketContext = Callable[[MessageInput, list[Evidence]], Awaitable[list[MarketMove]]]


class EmbeddingIdentity(Protocol):
    @property
    def fingerprint(self) -> str: ...


class DocumentEmbedder(EmbeddingIdentity, Protocol):
    async def embed_documents(self, texts: list[str]) -> list[list[float]]: ...


class SearchInference(EmbeddingIdentity, Protocol):
    async def embed_query(self, text: str) -> list[float]: ...

    async def rerank(self, query: str, documents: list[str]) -> list[tuple[int, float]]: ...


class RuntimeInference(SearchInference, Protocol):
    async def health(self) -> bool: ...

    async def aclose(self) -> None: ...
