from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from economy import FakeModels, document

from economy_flow_rag.database import migrate
from economy_flow_rag.document_ingestion import publish_document
from economy_flow_rag.market_data import save_calendar
from economy_flow_rag.models import MessageInput
from economy_flow_rag.relative_dates import previous_session, relative_range, seoul_today
from economy_flow_rag.retrieval import bind_retriever

TUESDAY = date(2026, 2, 3)
MONDAY = date(2026, 2, 9)
FRIDAY = date(2026, 2, 6)


@pytest.mark.parametrize(
    ("question", "as_of", "session", "expected"),
    [
        ("오늘 공시 알려줘", TUESDAY, None, (TUESDAY, TUESDAY)),
        ("어제 나온 발표", TUESDAY, date(2026, 2, 2), (date(2026, 2, 2), date(2026, 2, 2))),
        ("어제 나온 발표", MONDAY, FRIDAY, (FRIDAY, date(2026, 2, 8))),
        (
            "어제 나온 발표",
            date(2026, 2, 16),
            date(2026, 2, 13),
            (date(2026, 2, 13), date(2026, 2, 15)),
        ),
        ("어제 나온 발표", TUESDAY, None, (date(2026, 2, 2), date(2026, 2, 2))),
        (
            "어제 나온 발표",
            date(2026, 2, 18),
            date(2026, 2, 13),
            (date(2026, 2, 13), date(2026, 2, 17)),
        ),
        ("이번 주 소식", MONDAY, None, (MONDAY, MONDAY)),
        ("이번주 소식", date(2026, 2, 12), None, (MONDAY, date(2026, 2, 12))),
        ("지난주 소식", date(2026, 2, 12), None, (date(2026, 2, 2), date(2026, 2, 8))),
        ("지난 주 소식", MONDAY, None, (date(2026, 2, 2), date(2026, 2, 8))),
        ("오늘 어제 지난주", TUESDAY, date(2026, 2, 2), (TUESDAY, TUESDAY)),
        ("지난주와 오늘", TUESDAY, None, (date(2026, 1, 26), date(2026, 2, 1))),
        ("금리 흐름 알려줘", TUESDAY, date(2026, 2, 2), None),
        ("삼성전자 이번 주주총회 안건 알려줘", TUESDAY, None, None),
        ("지난 주총에서 결의된 배당", TUESDAY, None, None),
        ("SK하이닉스 지난 주가 흐름", TUESDAY, None, None),
        ("지난 주요 지표 발표 정리해줘", TUESDAY, None, None),
        ("이번 주제와 관련된 공시", TUESDAY, None, None),
        ("이번주 공시", MONDAY, None, (MONDAY, MONDAY)),
        ("지난주 발표", MONDAY, None, (date(2026, 2, 2), date(2026, 2, 8))),
        ("오늘날 반도체 산업 흐름", TUESDAY, None, None),
        ("지난주에 나온 발표", MONDAY, None, (date(2026, 2, 2), date(2026, 2, 8))),
        ("yesterday news", TUESDAY, date(2026, 2, 2), None),
    ],
)
def test_relative_range(
    question: str, as_of: date, session: date | None, expected: tuple[date, date] | None
) -> None:
    assert relative_range(question, as_of, session) == expected


def test_seoul_today_is_the_korean_calendar_date() -> None:
    assert seoul_today(datetime(2026, 2, 2, 16, 0, tzinfo=UTC)) == TUESDAY
    assert seoul_today(datetime(2026, 2, 3, 14, 59, tzinfo=UTC)) == TUESDAY


async def test_previous_session_is_the_latest_before_as_of(empty_schema: str) -> None:
    await migrate(empty_schema)
    assert await previous_session(empty_schema, MONDAY) is None
    sessions = [date(2026, 2, 2), date(2026, 2, 3), FRIDAY]
    await save_calendar(empty_schema, "test", "KRX", date(2026, 2, 2), FRIDAY, sessions)
    assert await previous_session(empty_schema, MONDAY) == FRIDAY
    assert await previous_session(empty_schema, date(2026, 2, 2)) is None


async def test_stale_calendar_counts_as_no_calendar(empty_schema: str) -> None:
    await migrate(empty_schema)
    await save_calendar(empty_schema, "test", "KRX", date(2026, 2, 2), FRIDAY, [FRIDAY])
    assert await previous_session(empty_schema, MONDAY) == FRIDAY
    assert await previous_session(empty_schema, date(2026, 2, 13)) == FRIDAY
    assert await previous_session(empty_schema, date(2026, 2, 14)) is None
    friday = date(2026, 2, 13)
    await save_calendar(empty_schema, "test", "KRX", date(2026, 2, 7), friday, [friday])
    assert await previous_session(empty_schema, date(2026, 2, 16)) == friday


async def seed_dated(dsn: str) -> None:
    await migrate(dsn)
    await save_calendar(dsn, "test", "KRX", FRIDAY, FRIDAY, [FRIDAY])
    for day in (date(2026, 2, 5), FRIDAY, date(2026, 2, 8), MONDAY):
        await publish_document(
            dsn,
            FakeModels(),
            document(
                f"기준금리를 동결했다 {day}",
                source_url=f"https://example.org/{day}",
                published_at=day,
            ),
        )


async def found(
    dsn: str,
    question: str,
    as_of: date,
    published_from: date | None = None,
    published_to: date | None = None,
) -> set[str]:
    message = MessageInput(
        request_id=uuid4(),
        question=question,
        published_from=published_from,
        published_to=published_to,
    )
    search = bind_retriever(dsn, FakeModels())
    return {item.source_url[-10:] for item in await search(question, message, as_of)}


async def test_retrieval_never_returns_documents_after_as_of(empty_schema: str) -> None:
    await seed_dated(empty_schema)
    assert await found(empty_schema, "금리", date(2026, 2, 7)) == {"2026-02-05", "2026-02-06"}
    assert await found(empty_schema, "금리", MONDAY) == {
        "2026-02-05",
        "2026-02-06",
        "2026-02-08",
        "2026-02-09",
    }


async def test_relative_expression_sets_the_published_range(empty_schema: str) -> None:
    await seed_dated(empty_schema)
    assert await found(empty_schema, "어제 금리", MONDAY) == {"2026-02-06", "2026-02-08"}
    assert await found(empty_schema, "오늘 금리", MONDAY) == {"2026-02-09"}
    assert await found(empty_schema, "지난주 금리", MONDAY) == {
        "2026-02-05",
        "2026-02-06",
        "2026-02-08",
    }


async def test_user_filters_win_and_stay_capped_at_as_of(empty_schema: str) -> None:
    await seed_dated(empty_schema)
    day = date(2026, 2, 5)
    assert await found(empty_schema, "어제 금리", MONDAY, day, day) == {"2026-02-05"}
    assert await found(empty_schema, "금리", FRIDAY, published_from=FRIDAY) == {"2026-02-06"}
    assert await found(empty_schema, "금리", FRIDAY, published_from=MONDAY) == set()


async def test_search_normalizes_the_query_before_every_stage(empty_schema: str) -> None:
    await seed_dated(empty_schema)
    seen: list[str] = []

    class Recording(FakeModels):
        async def embed_query(self, text: str) -> list[float]:
            seen.append(text)
            return await super().embed_query(text)

        async def rerank(self, query: str, documents: list[str]) -> list[tuple[int, float]]:
            seen.append(query)
            return await super().rerank(query, documents)

    message = MessageInput(request_id=uuid4(), question="금리")
    search = bind_retriever(empty_schema, Recording())
    assert await search("  ＦＯＭＣ（㈜） 기준금리\u3000  동결\n", message, MONDAY)
    assert seen == ["FOMC(㈜) 기준금리 동결", "FOMC(㈜) 기준금리 동결"]
