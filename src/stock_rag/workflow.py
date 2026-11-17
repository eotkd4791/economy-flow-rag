import logging
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any, NotRequired, Protocol, TypedDict

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from pydantic import ValidationError

from stock_rag.models import AnswerDraft, MessageInput, Preferences
from stock_rag.retrieval import Evidence

logger = logging.getLogger(__name__)
ABSTENTION = "수집된 리포트에서 질문에 답할 충분한 근거를 확인하지 못했습니다."


class Generator(Protocol):
    async def resolve(self, question: str, history: list[dict[str, str]]) -> str: ...

    async def answer(
        self,
        question: str,
        evidence: list[Evidence],
        preferences: Preferences,
        repair: bool = False,
    ) -> AnswerDraft: ...


class TurnInput(TypedDict):
    question: str
    message: dict[str, Any]
    preferences: dict[str, str]
    history: NotRequired[list[dict[str, str]]]


class State(TurnInput):
    query: str
    evidence: list[dict[str, Any]]
    draft: dict[str, Any]
    response: dict[str, Any]
    completed_request: NotRequired[str]


class StateUpdate(TypedDict, total=False):
    query: str
    evidence: list[dict[str, Any]]
    draft: dict[str, Any]
    response: dict[str, Any]
    history: list[dict[str, str]]
    completed_request: str


Retriever = Callable[[str, MessageInput], Awaitable[list[Evidence]]]


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def validate_answer(draft: dict[str, Any], evidence: list[Evidence]) -> dict[str, Any] | None:
    try:
        parsed = AnswerDraft.model_validate(draft)
    except ValidationError:
        return None
    if parsed.status == "insufficient_evidence":
        return {"status": "insufficient_evidence", "answer": ABSTENTION, "citations": []}
    if not parsed.answer.strip() or not parsed.citations:
        return None
    sources = {item.chunk_id: item for item in evidence}
    citations = []
    for citation in parsed.citations:
        source = sources.get(citation.chunk_id)
        if (
            not source
            or len(normalize(citation.quote)) < 4
            or normalize(citation.quote) not in normalize(source.content)
        ):
            return None
        citations.append(
            {
                "chunk_id": source.chunk_id,
                "report_id": source.report_id,
                "publisher": source.publisher,
                "published_at": source.published_at.isoformat(),
                "page": source.page,
                "source_url": source.source_url,
                "quote": citation.quote,
            }
        )
    referenced = set(re.findall(r"\[([^\[\]]+)\]", parsed.answer))
    if not referenced.issubset({item.chunk_id for item in parsed.citations}):
        return None
    markers = " ".join(
        f"[{identifier}]"
        for identifier in dict.fromkeys(item.chunk_id for item in parsed.citations)
        if f"[{identifier}]" not in parsed.answer
    )
    answer = f"{parsed.answer} {markers}".strip()
    return {"status": "answered", "answer": answer, "citations": citations}


def build_workflow(
    generator: Generator, retriever: Retriever, checkpointer: AsyncPostgresSaver
) -> CompiledStateGraph[State, None, TurnInput, State]:
    async def resolve(state: TurnInput) -> StateUpdate:
        started = time.monotonic()
        query = await generator.resolve(state["question"], state.get("history", []))
        logger.info(
            "stage",
            extra={"stage": "resolve", "duration_ms": round((time.monotonic() - started) * 1000)},
        )
        return {"query": query, "evidence": [], "draft": {}, "response": {}}

    async def retrieve(state: State) -> StateUpdate:
        started = time.monotonic()
        documents = await retriever(state["query"], MessageInput.model_validate(state["message"]))
        bounded: list[Evidence] = []
        remaining = 8000
        for document in documents[:5]:
            content = document.content[: min(1600, remaining)]
            if content:
                bounded.append(document.model_copy(update={"content": content}))
                remaining -= len(content)
        logger.info(
            "stage",
            extra={
                "stage": "retrieve_rerank",
                "duration_ms": round((time.monotonic() - started) * 1000),
                "evidence_count": len(bounded),
            },
        )
        return {"evidence": [item.model_dump(mode="json") for item in bounded]}

    async def generate(state: State) -> StateUpdate:
        documents = [Evidence.model_validate(item) for item in state["evidence"]]
        if not documents:
            return {"draft": {"status": "insufficient_evidence", "answer": "", "citations": []}}
        draft = await generator.answer(
            state["query"], documents, Preferences.model_validate(state["preferences"])
        )
        return {"draft": draft.model_dump()}

    async def validate(state: State) -> StateUpdate:
        documents = [Evidence.model_validate(item) for item in state["evidence"]]
        result = validate_answer(state["draft"], documents)
        if result is None:
            repaired = await generator.answer(
                state["query"], documents, Preferences.model_validate(state["preferences"]), True
            )
            result = validate_answer(repaired.model_dump(), documents)
        if result is None:
            result = dict[str, Any](status="insufficient_evidence", answer=ABSTENTION, citations=[])
        request_id = str(state["message"]["request_id"])
        result["request_id"] = request_id
        history = state.get("history", [])[-6:] + [
            {"role": "user", "content": state["question"]},
            {"role": "assistant", "content": result["answer"][:6000]},
        ]
        return {"response": result, "history": history, "completed_request": request_id}

    graph = StateGraph(State, input_schema=TurnInput)
    graph.add_node("resolve", resolve)
    graph.add_node("retrieve", retrieve)
    graph.add_node("generate", generate)
    graph.add_node("validate", validate)
    graph.add_edge(START, "resolve")
    graph.add_edge("resolve", "retrieve")
    graph.add_edge("retrieve", "generate")
    graph.add_edge("generate", "validate")
    graph.add_edge("validate", END)
    return graph.compile(checkpointer=checkpointer)
