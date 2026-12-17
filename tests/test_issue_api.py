from collections.abc import AsyncIterator
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import httpx
import psycopg
import pytest
from economy import FakeModels, document
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from economy_flow_rag.api import create_app
from economy_flow_rag.database import migrate
from economy_flow_rag.document_ingestion import publish_document
from economy_flow_rag.documents import Instrument
from economy_flow_rag.domain import Evidence, HistoryMessage
from economy_flow_rag.generation import GenerationError
from economy_flow_rag.issues import link_issue
from economy_flow_rag.market_data import Bar, save_bars, save_calendar
from economy_flow_rag.models import AnswerDraft, CitationDraft, Preferences
from economy_flow_rag.settings import Settings

TOKEN = "alice-test-token-0000000000000000"
APPLE = Instrument(market="US", symbol="AAPL")
SESSIONS = [date(2026, 1, 16)] + [
    day
    for day in (date(2026, 1, 20) + timedelta(days=offset) for offset in range(31))
    if day.weekday() < 5
][:20]
STOCK = {0: 100, 1: 110, 5: 90, 20: 120}
INDEX = {0: 1000, 1: 1020, 5: 1050, 20: 1100}


class Models(FakeModels):
    async def health(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None


class Generator:
    status = "answered"
    selected: list[str] | None = None
    fail_selection = False

    def __init__(self) -> None:
        self.offered: list[dict[str, str]] = []

    async def select_events(self, question: str, events: dict[str, str]) -> list[str]:
        self.offered.append(events)
        if self.fail_selection:
            raise GenerationError("selection failed")
        return list(events) if self.selected is None else self.selected

    async def resolve(self, question: str, history: list[HistoryMessage]) -> str:
        return question

    async def answer(
        self,
        question: str,
        evidence: list[Evidence],
        preferences: Preferences,
        repair: bool = False,
    ) -> AnswerDraft:
        if self.status != "answered":
            return AnswerDraft(status="insufficient_evidence", answer="", citations=[])
        return AnswerDraft(
            status="answered",
            answer="매출이 늘었습니다.",
            citations=[CitationDraft(chunk_id=evidence[0].chunk_id, quote="iPhone demand")],
        )


def bar(key: str, session: date, close: int) -> Bar:
    price = Decimal(close)
    return Bar(
        instrument_key=key,
        provider="yfinance",
        session_date=session,
        open=price,
        high=price,
        low=price,
        close=price,
        currency="USD",
        source_url="https://finance.yahoo.com/",
    )


async def seed(dsn: str, with_prices: bool = True) -> str:
    await migrate(dsn)
    async with AsyncPostgresSaver.from_conn_string(dsn) as saver:
        await saver.setup()
    filing = document(
        "Net sales increased because iPhone demand was higher.",
        source_url="https://www.sec.gov/a.htm",
        source_type="edgar",
        provider="sec",
        language="en",
        instruments=[APPLE],
    )
    published = await publish_document(dsn, Models(), filing)
    if with_prices:
        await save_bars(
            dsn,
            [
                bar(key, session, closes.get(number, closes[0]))
                for key, closes in (("US:AAPL", STOCK), ("INDEX:SP500", INDEX))
                for number, session in enumerate(SESSIONS)
            ],
        )
        await save_calendar(dsn, "yfinance", "US", SESSIONS[0], SESSIONS[-1], SESSIONS)
    return await link_issue(
        dsn,
        issue_key="sec:1",
        occurred_on=date(2026, 1, 17),
        title="Apple 10-Q",
        origin="disclosure",
        version_id=published.version_id,
        instruments=[APPLE],
    )


async def client_for(dsn: str, generator: Generator) -> AsyncIterator[httpx.AsyncClient]:
    settings = Settings(database_url=dsn, auth_tokens={TOKEN: "alice"})
    app = create_app(settings, generator=generator, inference=Models())
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {TOKEN}"},
        ) as client:
            yield client


async def ask(client: httpx.AsyncClient, **body: str) -> tuple[str, dict]:
    path = f"/threads/{(await client.post('/threads')).json()['id']}/messages"
    payload = {"request_id": str(uuid4()), "question": "애플 실적 이슈와 등락은?", **body}
    result = await client.post(path, json=payload)
    assert result.status_code == 200, result.text
    return path, {**result.json(), "sent": payload}


async def test_answer_carries_citation_and_computed_moves(empty_schema: str) -> None:
    issue_id = await seed(empty_schema)
    async for client in client_for(empty_schema, Generator()):
        path, answer = await ask(client)
        assert answer["citations"][0]["source_url"] == "https://www.sec.gov/a.htm"
        assert answer["citations"][0]["locator"] == "section 1"
        moves = answer["market_moves"]
        assert [Decimal(move["excess_pct_point"]) for move in moves] == [8, -15, 10]
        assert all(move["issue_id"] == issue_id and len(move["bar_ids"]) == 4 for move in moves)
        assert "+10.00%, INDEX:SP500 +2.00%, 초과 +8.00%p" in answer["answer"]
        await save_bars(empty_schema, [bar("US:AAPL", SESSIONS[1], 150)])
        sent = answer.pop("sent")
        assert (await client.post(path, json=sent)).json() == answer
        _, explicit = await ask(client, issue_id=issue_id, instrument="US:AAPL")
        assert Decimal(explicit["market_moves"][0]["return_pct"]) == 50
        _, unrelated = await ask(client, issue_id=str(uuid4()))
        assert "market_moves" not in unrelated
        assert "move_averages" not in answer and "평균" not in answer["answer"]


async def test_missing_prices_are_null_and_abstention_has_no_moves(empty_schema: str) -> None:
    await seed(empty_schema, with_prices=False)
    generator = Generator()
    async for client in client_for(empty_schema, generator):
        _, answer = await ask(client)
        assert {move["return_pct"] for move in answer["market_moves"]} == {None}
        assert "산출 불가(no_base_session)" in answer["answer"]
        generator.status = "insufficient_evidence"
        _, abstained = await ask(client)
        assert "market_moves" not in abstained and "거래일" not in abstained["answer"]


async def test_server_answers_a_market_reaction_question_the_model_abstained_on(
    empty_schema: str,
) -> None:
    issue_id = await seed(empty_schema)
    generator = Generator()
    generator.status = "insufficient_evidence"
    async for client in client_for(empty_schema, generator):
        _, answer = await ask(client, question="애플 10-Q 이후 주가는 어땠어?")
        assert answer["status"] == "answered"
        assert generator.offered == [{issue_id: "Apple 10-Q (2026-01-17)"}]
        assert answer["answer"].startswith("- Apple 10-Q: 2026-01-17 [")
        assert [item["source_url"] for item in answer["citations"]] == ["https://www.sec.gov/a.htm"]
        moves = answer["market_moves"]
        assert [Decimal(move["excess_pct_point"]) for move in moves] == [8, -15, 10]
        assert "인과관계를 뜻하지 않습니다" in answer["answer"]


async def test_server_keeps_the_abstention_when_no_event_fits(
    empty_schema: str, caplog: pytest.LogCaptureFixture
) -> None:
    issue_id = await seed(empty_schema)
    generator = Generator()
    generator.status = "insufficient_evidence"
    async for client in client_for(empty_schema, generator):
        _, unrelated = await ask(client, question="애플 10-Q 요약해줘")
        assert generator.offered == []
        generator.selected = []
        _, unchosen = await ask(client, question="애플 10-Q 이후 주가는 어땠어?")
        generator.selected = ["not-offered"]
        _, unknown = await ask(client, question="애플 10-Q 이후 주가는 어땠어?")
        generator.selected = None
        generator.fail_selection = True
        _, failed = await ask(client, question="애플 10-Q 이후 주가는 어땠어?")
        assert "select_events_failed" in caplog.messages
        generator.fail_selection = False
        _, other = await ask(
            client, question="애플 10-Q 이후 주가는 어땠어?", issue_id=str(uuid4())
        )
        _, named = await ask(client, question="애플 10-Q 이후 주가는 어땠어?", issue_id=issue_id)
        assert named["status"] == "answered"
        for result in (unrelated, unchosen, unknown, failed, other):
            assert result["status"] == "insufficient_evidence"
            assert "market_moves" not in result and result["citations"] == []


async def test_server_never_answers_advice_or_a_reaction_only_in_the_rewritten_query(
    empty_schema: str,
) -> None:
    await seed(empty_schema)

    class Rewriting(Generator):
        async def resolve(self, question: str, history: list[HistoryMessage]) -> str:
            return f"{question} 애플 주가 상승"

    generator = Rewriting()
    generator.status = "insufficient_evidence"
    async for client in client_for(empty_schema, generator):
        questions = ("그럼 애플은?", "그럼 지금 애플 사야 해?", "애플 주가 올랐는데 지금 매수해?")
        for question in questions:
            _, result = await ask(client, question=question)
            assert result["status"] == "insufficient_evidence", question
        assert generator.offered == []


async def test_server_answer_carries_only_the_chosen_issue_moves(empty_schema: str) -> None:
    await seed(empty_schema)
    async with await psycopg.AsyncConnection.connect(empty_schema) as connection:
        row = await (await connection.execute("SELECT version_id FROM issue_documents")).fetchone()
    assert row
    amended = await link_issue(
        empty_schema,
        issue_key="sec:2",
        occurred_on=date(2026, 1, 21),
        title="[기재정정] Apple 10-Q",
        origin="disclosure",
        version_id=str(row[0]),
        instruments=[APPLE],
    )
    generator = Generator()
    generator.status = "insufficient_evidence"
    generator.selected = [amended]
    async for client in client_for(empty_schema, generator):
        _, answer = await ask(client, question="애플 10-Q 정정 뒤 주가는 어땠어?")
        assert answer["answer"].startswith("- (기재정정) Apple 10-Q: 2026-01-21 [")
        assert {move["issue_id"] for move in answer["market_moves"]} == {amended}


async def test_named_issue_is_cited_from_its_own_document(empty_schema: str) -> None:
    issue_id = await seed(empty_schema)
    other = document(
        "Apple 10-Q 이후 주가 분석 메모입니다.",
        source_url="https://example.org/memo",
        source_type="manual_html",
        provider="manual",
        language="ko",
    )
    await publish_document(empty_schema, Models(), other)
    generator = Generator()
    generator.status = "insufficient_evidence"
    async for client in client_for(empty_schema, generator):
        _, answer = await ask(client, question="애플 10-Q 이후 주가는 어땠어?", issue_id=issue_id)
        assert [item["source_url"] for item in answer["citations"]] == ["https://www.sec.gov/a.htm"]
