import logging
import time
from datetime import date

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from economy_flow_rag.answer_validation import ABSTENTION as ABSTENTION
from economy_flow_rag.answer_validation import normalize as normalize
from economy_flow_rag.answer_validation import validate_answer as validate_answer
from economy_flow_rag.domain import Evidence, HistoryMessage
from economy_flow_rag.interfaces import Generator as Generator
from economy_flow_rag.interfaces import MarketContext
from economy_flow_rag.interfaces import Retriever as Retriever
from economy_flow_rag.market_context import average_moves, describe_moves
from economy_flow_rag.models import MessageInput, Preferences
from economy_flow_rag.workflow_state import (
    AnswerPayload,
    ValidatedAnswer,
    serialize_draft,
    serialize_evidence,
)
from economy_flow_rag.workflow_state import State as State
from economy_flow_rag.workflow_state import StateUpdate as StateUpdate
from economy_flow_rag.workflow_state import TurnInput as TurnInput

logger = logging.getLogger(__name__)


def build_workflow(
    generator: Generator,
    retriever: Retriever,
    checkpointer: AsyncPostgresSaver,
    market_context: MarketContext | None = None,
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
        documents = await retriever(
            state["query"],
            MessageInput.model_validate(state["message"]),
            date.fromisoformat(state["as_of"]),
        )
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
        return {"evidence": [serialize_evidence(item) for item in bounded]}

    async def generate(state: State) -> StateUpdate:
        documents = [Evidence.model_validate(item) for item in state["evidence"]]
        if not documents:
            return {"draft": {"status": "insufficient_evidence", "answer": "", "citations": []}}
        draft = await generator.answer(
            state["query"], documents, Preferences.model_validate(state["preferences"])
        )
        return {"draft": serialize_draft(draft)}

    async def validate(state: State) -> StateUpdate:
        documents = [Evidence.model_validate(item) for item in state["evidence"]]
        result = validate_answer(state["draft"], documents)
        if result is None:
            repaired = await generator.answer(
                state["query"], documents, Preferences.model_validate(state["preferences"]), True
            )
            result = validate_answer(serialize_draft(repaired), documents)
        if result is None:
            result = ValidatedAnswer(
                status="insufficient_evidence", answer=ABSTENTION, citations=[]
            )
        request_id = str(state["message"]["request_id"])
        response: AnswerPayload = {**result, "request_id": request_id}
        if market_context and response["status"] == "answered":
            cited = {citation["chunk_id"] for citation in response["citations"]}
            moves = await market_context(
                MessageInput.model_validate(state["message"]),
                [item for item in documents if item.chunk_id in cited],
            )
            if moves:
                response["answer"] += "\n\n" + describe_moves(moves)
                response["market_moves"] = [move.model_dump(mode="json") for move in moves]
                if averages := average_moves(moves):
                    response["move_averages"] = [a.model_dump(mode="json") for a in averages]
        history: list[HistoryMessage] = state.get("history", [])[-6:] + [
            {"role": "user", "content": state["question"]},
            {"role": "assistant", "content": response["answer"][:6000]},
        ]
        return {"response": response, "history": history, "completed_request": request_id}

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
