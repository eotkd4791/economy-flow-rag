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
from economy_flow_rag.generation import GenerationError
from economy_flow_rag.interfaces import Generator as Generator
from economy_flow_rag.interfaces import MarketContext
from economy_flow_rag.interfaces import Retriever as Retriever
from economy_flow_rag.issue_returns import MarketMove
from economy_flow_rag.market_context import (
    TRADE_REFUSAL,
    asks_market_reaction,
    asks_trade_advice,
    average_moves,
    describe_moves,
)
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


async def reaction_answer(
    generator: Generator,
    market_context: MarketContext,
    query: str,
    message: MessageInput,
    documents: list[Evidence],
    as_of: date,
) -> tuple[ValidatedAnswer, set[str]] | None:
    """An answer the server writes when the model abstained on how prices moved after events.

    The excerpts document the events but not the moves, which only the server computes, so a
    model following the evidence rule abstains. The model only picks which events the question
    means; the lines, citations and moves are the server's. The reaction check reads the user's
    own words, not the rewritten query, which can add price terms from the history. Returns the
    answer with the chosen issue ids, the only issues whose moves it may carry.
    """
    if not asks_market_reaction(message.question):
        return None
    linked_only = message.model_copy(update={"issue_id": None})
    wanted = str(message.issue_id) if message.issue_id else None
    events: dict[str, tuple[Evidence, MarketMove]] = {}
    for item in documents:
        for move in await market_context(linked_only, [item], as_of):
            key = move.issue_id
            if (
                move.unavailable_reason is None
                and key
                and key not in events
                and wanted in (None, key)
            ):
                events[key] = (item, move)
    if not events:
        return None
    try:
        chosen = await generator.select_events(
            query,
            {key: f"{move.issue_title} ({move.issue_date})" for key, (_, move) in events.items()},
        )
    except GenerationError as error:
        logger.warning("select_events_failed", extra={"stage": type(error).__name__})
        return None
    lines: list[str] = []
    citations: list[dict[str, str]] = []
    kept = [key for key in dict.fromkeys(chosen) if key in events]
    for key in kept:
        item, move = events[key]
        title = (move.issue_title or "").replace("[", "(").replace("]", ")")
        lines.append(f"- {title}: {move.issue_date} [{item.chunk_id}]")
        quote = next(
            (line.strip() for line in item.content.splitlines() if len(line.strip()) >= 4),
            " ".join(item.content.split()),
        )
        citations.append({"chunk_id": item.chunk_id, "quote": quote[:300]})
    if not lines:
        return None
    answer = validate_answer(
        {"status": "answered", "answer": "\n".join(lines), "citations": citations}, documents
    )
    return (answer, set(kept)) if answer else None


def finish(state: TurnInput, response: AnswerPayload) -> StateUpdate:
    """Record the turn in the history the next question is resolved against."""
    history: list[HistoryMessage] = state.get("history", [])[-6:] + [
        {"role": "user", "content": state["question"]},
        {"role": "assistant", "content": response["answer"][:6000]},
    ]
    return {"response": response, "history": history, "completed_request": response["request_id"]}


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
        chosen: set[str] | None = None
        if market_context and result["status"] == "insufficient_evidence" and documents:
            if fallback := await reaction_answer(
                generator,
                market_context,
                state["query"],
                MessageInput.model_validate(state["message"]),
                documents,
                date.fromisoformat(state["as_of"]),
            ):
                result, chosen = fallback
        request_id = str(state["message"]["request_id"])
        response: AnswerPayload = {**result, "request_id": request_id}
        if market_context and response["status"] == "answered":
            cited = {citation["chunk_id"] for citation in response["citations"]}
            moves = await market_context(
                MessageInput.model_validate(state["message"]),
                [item for item in documents if item.chunk_id in cited],
                date.fromisoformat(state["as_of"]),
            )
            if chosen is not None:
                moves = [move for move in moves if move.issue_id in chosen]
            if moves:
                response["answer"] += "\n\n" + describe_moves(moves)
                response["market_moves"] = [move.model_dump(mode="json") for move in moves]
                if averages := average_moves(moves):
                    response["move_averages"] = [a.model_dump(mode="json") for a in averages]
        return finish(state, response)

    async def refuse(state: TurnInput) -> StateUpdate:
        """Answer a buy or sell question without searching or calling the model."""
        response: AnswerPayload = {
            "status": "insufficient_evidence",
            "answer": TRADE_REFUSAL,
            "citations": [],
            "request_id": str(state["message"]["request_id"]),
        }
        return {"query": state["question"], "evidence": [], "draft": {}, **finish(state, response)}

    graph = StateGraph(State, input_schema=TurnInput)
    graph.add_node("resolve", resolve)
    graph.add_node("retrieve", retrieve)
    graph.add_node("generate", generate)
    graph.add_node("validate", validate)
    graph.add_node("refuse", refuse)
    graph.add_conditional_edges(
        START,
        lambda state: "refuse" if asks_trade_advice(state["question"]) else "resolve",
        ["refuse", "resolve"],
    )
    graph.add_edge("refuse", END)
    graph.add_edge("resolve", "retrieve")
    graph.add_edge("retrieve", "generate")
    graph.add_edge("generate", "validate")
    graph.add_edge("validate", END)
    return graph.compile(checkpointer=checkpointer)
