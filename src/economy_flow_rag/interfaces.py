from collections.abc import Awaitable, Callable
from datetime import date
from typing import Protocol

from economy_flow_rag.domain import Evidence, HistoryMessage
from economy_flow_rag.issue_returns import MarketMove
from economy_flow_rag.models import AnswerDraft, MessageInput, Preferences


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


class EventSelector(Protocol):
    async def select_events(self, question: str, events: dict[str, str]) -> list[str]:
        """The ids, among `events` (id to label), of the events the question asks about."""
        ...


class Generator(QuestionResolver, AnswerGenerator, EventSelector, Protocol): ...


Retriever = Callable[[str, MessageInput, date], Awaitable[list[Evidence]]]


MarketContext = Callable[[MessageInput, list[Evidence], date], Awaitable[list[MarketMove]]]


class EmbeddingIdentity(Protocol):
    @property
    def fingerprint(self) -> str: ...


class DocumentEmbedder(EmbeddingIdentity, Protocol):
    async def embed_documents(self, title: str, texts: list[str]) -> list[list[float]]: ...


class SearchInference(EmbeddingIdentity, Protocol):
    async def embed_query(self, text: str) -> list[float]: ...

    async def rerank(self, query: str, documents: list[str]) -> list[tuple[int, float]]: ...


class RuntimeInference(SearchInference, Protocol):
    async def health(self) -> bool: ...

    async def aclose(self) -> None: ...
