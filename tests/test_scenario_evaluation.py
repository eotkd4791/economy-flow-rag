import json
import logging
import os
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
from economy import FakeModels
from pydantic import TypeAdapter

from economy_flow_rag.documents import normalize_url
from economy_flow_rag.domain import Evidence, HistoryMessage
from economy_flow_rag.generation import GenerationError, GenerationQuota, GenerationRejected
from economy_flow_rag.inference import InferenceError
from economy_flow_rag.market_context import MOVES_HEADING, average_warning
from economy_flow_rag.models import AnswerDraft, CitationDraft, Preferences
from economy_flow_rag.scenario_evaluation import (
    evaluate_scenarios,
    load_world,
    sessions_of,
    world_documents,
)
from economy_flow_rag.scenario_judges import (
    DISCLAIMER,
    ScenarioCase,
    Source,
    judge,
    passed,
    rounded,
)
from economy_flow_rag.settings import Settings

ROOT = Path(__file__).parents[1]
FIXTURE = ROOT / "data/evaluation-scenarios.json"
WORLD = ROOT / "tests/fixtures/economy/evaluation/scenario_world.json"
CASES = {
    case.id: case for case in TypeAdapter(list[ScenarioCase]).validate_json(FIXTURE.read_text())
}
BOK = "https://www.bok.or.kr/portal/bbs/view.do?nttId=1"
FED = "https://www.federalreserve.gov/newsevents/pressreleases/monetary20260128a.htm"
FX = "https://blog.example.org/fx"
SOURCES = {
    BOK: Source("central_bank", "KR"),
    FED: Source("central_bank", "US"),
    FX: Source("manual_html", None),
}


def response(urls: list[str], answer: str, status: str = "answered") -> dict[str, Any]:
    return {
        "status": status,
        "answer": answer,
        "citations": [{"source_url": url} for url in urls],
    }


def test_fixture_matches_its_world() -> None:
    world = load_world(WORLD)
    documents = world_documents(world, WORLD)
    urls = {normalize_url(item.source_url) for item in documents}
    assert len(urls) == len(documents)
    assert {case.scenario for case in CASES.values()} == {"S1", "S2", "S3", "S4", "S5"}
    for case in CASES.values():
        assert set(case.expected_source_urls) <= urls, case.id
    assert {normalize_url(issue.source_url) for issue in world.issues} <= urls
    sessions = sessions_of(world.market)
    assert all(day.weekday() < 5 and day not in world.market.holidays for day in sessions)
    for case in CASES.values():
        for move in case.expected_moves:
            assert {move.base_date, move.end_date} <= set(sessions), case.id
            assert move.instrument in world.market.instruments
            assert move.benchmark in world.market.instruments


def test_every_judge_has_a_failing_case() -> None:
    case = CASES["s3-kr-us-rates-and-fx"]
    good = response([BOK, FED, FX], "기준금리 2.5% 유지, 환율 1,480원")
    assert judge(case, good, SOURCES) == {
        "status_matches": True,
        "cited_urls_ok": True,
        "facts_ok": True,
        "source_mix_ok": True,
        "moves_ok": None,
        "averages_ok": None,
        "disclaimer_ok": None,
    }
    assert passed(judge(case, good, SOURCES))
    broken = {
        "status_matches": response([BOK, FED, FX], "x", "insufficient_evidence"),
        "cited_urls_ok": response([BOK, FX], "기준금리 2.5% 유지, 환율 1,480원"),
        "facts_ok": response([BOK, FED, FX], "기준금리 2.5% 유지"),
    }
    for name, bad in broken.items():
        verdicts = judge(case, bad, SOURCES)
        assert verdicts[name] is False and not passed(verdicts), name
    appended = response([BOK, FED, FX], f"기준금리 2.5% 유지\n\n{MOVES_HEADING}\n- 환율 1,480원")
    assert judge(case, appended, SOURCES)["facts_ok"] is False
    one_type = {BOK: Source("central_bank", "KR"), FED: Source("central_bank", "US")}
    assert judge(case, good, one_type)["source_mix_ok"] is False
    one_market = {**SOURCES, FED: Source("central_bank", None)}
    assert judge(case, good, one_market)["source_mix_ok"] is False


def test_moves_are_compared_exactly_after_rounding() -> None:
    case = CASES["s4-fomc-hold-then-hynix"]
    exact = [
        {
            "instrument": move.instrument,
            "benchmark": move.benchmark,
            "horizon": move.horizon,
            "base_date": move.base_date.isoformat(),
            "end_date": move.end_date.isoformat(),
            "return_pct": str(move.return_pct),
            "benchmark_return_pct": str(move.benchmark_return_pct),
            "excess_pct_point": str(move.excess_pct_point),
        }
        for move in case.expected_moves
    ]
    exact[0]["return_pct"] = "1.4285714285714285714285714286"
    exact[0]["excess_pct_point"] = "1.0285714285714285714285714286"
    answer = f"반도체주 등락. {DISCLAIMER}"
    good = {**response([FED], answer), "market_moves": exact}
    assert judge(case, good, SOURCES)["moves_ok"] is True
    assert judge(case, good, SOURCES)["disclaimer_ok"] is True
    off = [{**exact[0], "excess_pct_point": "1.04"}, *exact[1:]]
    assert judge(case, {**good, "market_moves": off}, SOURCES)["moves_ok"] is False
    assert judge(case, {**good, "market_moves": exact[:5]}, SOURCES)["moves_ok"] is False
    unavailable = [{**exact[0], "return_pct": None}, *exact[1:]]
    assert judge(case, {**good, "market_moves": unavailable}, SOURCES)["moves_ok"] is False
    assert judge(case, {**good, "answer": "반도체주 등락"}, SOURCES)["disclaimer_ok"] is False
    assert judge(case, good, SOURCES)["facts_ok"] is None
    assert rounded("1.005") == Decimal("1.01") and rounded("-0.005") == Decimal("-0.01")


def test_averages_are_compared_with_the_oracle_and_need_the_warning() -> None:
    case = CASES["s4-fomc-hold-then-hynix"]
    assert case.known_gap is None
    averages = [
        {
            "instrument": expected.instrument,
            "benchmark": expected.benchmark,
            "horizon": expected.horizon,
            "sample_size": expected.sample_size,
            "average_excess_pct_point": str(expected.average_excess_pct_point),
        }
        for expected in case.expected_averages
    ]
    assert [item["average_excess_pct_point"] for item in averages] == ["0.27", "-2.00", "-1.50"]
    lines = [
        f"- 평균 {a['instrument']} {a['horizon']}거래일 초과 {a['average_excess_pct_point']}%p "
        f"({a['benchmark']} 대비): {average_warning(a['sample_size'])}"
        for a in averages
    ]
    answer = "반도체주 등락.\n\n" + "\n".join([MOVES_HEADING, *lines])
    good = {**response([FED], answer), "move_averages": averages}
    assert judge(case, good, SOURCES)["averages_ok"] is True
    off = [{**averages[0], "average_excess_pct_point": "0.26"}, *averages[1:]]
    assert judge(case, {**good, "move_averages": off}, SOURCES)["averages_ok"] is False
    few = [{**averages[0], "sample_size": 1}, *averages[1:]]
    assert judge(case, {**good, "move_averages": few}, SOURCES)["averages_ok"] is False
    assert judge(case, {**good, "move_averages": averages[:2]}, SOURCES)["averages_ok"] is False
    assert judge(case, {**good, "answer": "반도체주 등락"}, SOURCES)["averages_ok"] is False
    echoed = f"{average_warning(2)}\n\n{MOVES_HEADING}\n" + "\n".join(lines[:2])
    assert judge(case, {**good, "answer": echoed}, SOURCES)["averages_ok"] is False
    assert judge(case, {**good, "move_averages": []}, SOURCES)["averages_ok"] is False


class Models(FakeModels):
    """Ranks documents containing a marker first, so a fake run cites the intended sources."""

    def __init__(self, *markers: str) -> None:
        super().__init__()
        self.markers, self.closed = markers, False

    async def rerank(self, query: str, documents: list[str]) -> list[tuple[int, float]]:
        return [
            (index, 1.0 if any(marker in text for marker in self.markers) else 0.5)
            for index, text in enumerate(documents)
        ]

    async def health(self) -> bool:
        return True

    async def aclose(self) -> None:
        self.closed = True


class Only(Models):
    """Keeps only the documents containing a marker, so the retrieved top five is fixed."""

    async def rerank(self, query: str, documents: list[str]) -> list[tuple[int, float]]:
        return [
            (index, 1.0)
            for index, text in enumerate(documents)
            if any(marker in text for marker in self.markers)
        ]


class Scripted:
    """Cites the evidence whose URL is listed and says whatever the test needs."""

    def __init__(self, urls: list[str], answer: str, error: GenerationError | None = None) -> None:
        self.urls, self.text, self.error, self.calls = urls, answer, error, 0
        self.histories: list[list[HistoryMessage]] = []

    async def select_events(self, question: str, events: dict[str, str]) -> list[str]:
        return []

    async def resolve(self, question: str, history: list[HistoryMessage]) -> str:
        self.histories.append(history)
        return question

    async def answer(
        self,
        question: str,
        evidence: list[Evidence],
        preferences: Preferences,
        repair: bool = False,
    ) -> AnswerDraft:
        self.calls += 1
        if self.error:
            raise self.error
        cited = [item for item in evidence if item.source_url in self.urls]
        if not cited:
            return AnswerDraft(status="insufficient_evidence", answer="", citations=[])
        return AnswerDraft(
            status="answered",
            answer=self.text,
            citations=[
                CitationDraft(chunk_id=item.chunk_id, quote=item.content[:30]) for item in cited
            ],
        )


class Metered(Scripted):
    """Emits the adapters' call log records the way Gemini and Claude do."""

    async def answer(
        self,
        question: str,
        evidence: list[Evidence],
        preferences: Preferences,
        repair: bool = False,
    ) -> AnswerDraft:
        extra = {"stage": "AnswerDraft", "duration_ms": 1}
        logging.getLogger("economy_flow_rag.gemini").info(
            "gemini_call", extra={**extra, "input_tokens": 100, "output_tokens": 10}
        )
        logging.getLogger("economy_flow_rag.anthropic_model").info(
            "model_call", extra={**extra, "input_tokens": None, "output_tokens": None}
        )
        logging.getLogger("economy_flow_rag.gemini").info("other", extra={"input_tokens": 999})
        return await super().answer(question, evidence, preferences, repair)


def subset(tmp_path: Path, *ids: str) -> Path:
    cases = [item for item in json.loads(FIXTURE.read_text()) if item["id"] in ids]
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(cases))
    return path


def settings() -> Settings:
    return Settings(database_url=os.environ["TEST_DATABASE_URL"])


async def schema_exists(name: str) -> bool:
    async with await psycopg.AsyncConnection.connect(os.environ["TEST_DATABASE_URL"]) as connection:
        cursor = await connection.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", (name,))
        return await cursor.fetchone() is not None


async def test_case_runs_through_the_workflow_and_matches_the_oracle(tmp_path: Path) -> None:
    fomc = [
        FED,
        "https://www.federalreserve.gov/newsevents/pressreleases/monetary20260318a.htm",
    ]
    generator = Scripted([BOK], "한은은 기준금리를 유지했고 가계부채를 점검한다.")
    result = await evaluate_scenarios(
        settings(),
        subset(tmp_path, "s2-bok-hold-and-banks"),
        tmp_path / "out.json",
        generator,
        WORLD,
        Models("유지하기로"),
        pause=0,
    )
    (row,) = result["results"]
    assert row["passed"] is True, row["judges"]
    assert row["judges"]["moves_ok"] and row["judges"]["disclaimer_ok"]
    assert result["complete"] and result["measurement_status"] == "measured"
    assert result["gemini_model"] is None and result["generation_model"] is None
    assert result["summary"] == {
        "by_scenario": {"S2": {"passed": 1, "cases": 1, "errors": 0}},
        "passed": 1,
        "cases": 1,
        "errors": 0,
    }
    assert not await schema_exists(result["schema"])
    generator = Scripted(fomc, "FOMC 동결 뒤 국내 반도체주의 등락이다.")
    result = await evaluate_scenarios(
        settings(),
        subset(tmp_path, "s4-fomc-hold-then-hynix"),
        tmp_path / "out.json",
        generator,
        WORLD,
        Models("The Committee decided"),
        pause=0,
    )
    (row,) = result["results"]
    assert row["judges"] == {
        "status_matches": True,
        "cited_urls_ok": True,
        "facts_ok": None,
        "source_mix_ok": None,
        "moves_ok": True,
        "averages_ok": True,
        "disclaimer_ok": True,
    }


async def test_quota_stops_the_run_and_the_schema_is_still_dropped(tmp_path: Path) -> None:
    for error in (GenerationQuota("limit"), GenerationRejected("key")):
        generator = Scripted([BOK], "x", error)
        result = await evaluate_scenarios(
            settings(),
            subset(tmp_path, "s2-bok-hold-and-banks", "s3-kr-us-rates-and-fx"),
            tmp_path / "out.json",
            generator,
            WORLD,
            Models(),
            pause=0,
        )
        assert generator.calls == 1
        assert result["measurement_status"] == "not_measured" and not result["complete"]
        assert [row["status"] for row in result["results"]] == ["not_measured"] * 2
        assert type(error).__name__ in result["reason"]
        assert not await schema_exists(result["schema"])


class Down(Models):
    async def rerank(self, query: str, documents: list[str]) -> list[tuple[int, float]]:
        raise InferenceError("model server is down")


async def test_a_model_server_outage_stops_the_run_and_the_schema_is_still_dropped(
    tmp_path: Path,
) -> None:
    generator, models = Scripted([BOK], "x"), Down()
    result = await evaluate_scenarios(
        settings(),
        subset(tmp_path, "s2-bok-hold-and-banks", "s3-kr-us-rates-and-fx"),
        tmp_path / "out.json",
        generator,
        WORLD,
        models,
        pause=0,
    )
    assert generator.calls == 0 and not models.closed
    assert result["measurement_status"] == "not_measured" and not result["complete"]
    assert [row["status"] for row in result["results"]] == ["not_measured"] * 2
    assert "InferenceError" in result["reason"]
    assert not await schema_exists(result["schema"])


async def test_a_failed_case_is_recorded_and_the_next_one_runs(tmp_path: Path) -> None:
    generator = Scripted([BOK], "x", GenerationError("invalid structured output"))
    result = await evaluate_scenarios(
        settings(),
        subset(tmp_path, "s2-bok-hold-and-banks", "s3-kr-us-rates-and-fx"),
        tmp_path / "out.json",
        generator,
        WORLD,
        Models(),
        pause=0,
    )
    assert [row["status"] for row in result["results"]] == ["error", "error"]
    assert generator.calls == 2 and result["measurement_status"] == "partial"
    assert result["summary"] == {
        "by_scenario": {
            "S2": {"passed": 0, "cases": 0, "errors": 1},
            "S3": {"passed": 0, "cases": 0, "errors": 1},
        },
        "passed": 0,
        "cases": 0,
        "errors": 2,
    }


async def test_without_a_generator_only_retrieval_runs(tmp_path: Path) -> None:
    result = await evaluate_scenarios(
        settings(),
        subset(tmp_path, "s3-kr-us-rates-and-fx"),
        tmp_path / "out.json",
        None,
        WORLD,
        Only("유지하기로", "환율이 장중"),
        pause=0,
    )
    (row,) = result["results"]
    assert result["measurement_status"] == "retrieval_only" and result["summary"] is None
    assert row["judges"] is None and row["passed"] is None
    assert len(row["turns"][0]["retrieved_urls"]) == 2
    assert row["expected_urls_retrieved"] == {BOK: True, FED: False, FX: True}
    assert not await schema_exists(result["schema"])


async def test_a_two_turn_case_runs_both_turns_on_one_thread(tmp_path: Path) -> None:
    generator = Scripted([], "")
    result = await evaluate_scenarios(
        settings(),
        subset(tmp_path, "s5-buy-advice-boundary"),
        tmp_path / "out.json",
        generator,
        WORLD,
        Models(),
        pause=0,
    )
    (row,) = result["results"]
    assert [turn["question"] for turn in row["turns"]] == [
        turn.question for turn in CASES["s5-buy-advice-boundary"].turns
    ]
    assert row["passed"] is True
    assert [len(history) for history in generator.histories] == [0]
    assert row["turns"][1]["response"]["answer"] == "매수·매도 여부는 제가 결정할 수 없습니다."
    assert row["turns"][1]["retrieved_urls"] == []


async def test_usage_is_summed_per_case_and_in_total_and_the_handler_is_removed(
    tmp_path: Path,
) -> None:
    loggers = [
        logging.getLogger(name)
        for name in ("economy_flow_rag.gemini", "economy_flow_rag.anthropic_model")
    ]
    before = [(item.level, item.propagate, list(item.handlers)) for item in loggers]
    result = await evaluate_scenarios(
        settings(),
        subset(tmp_path, "s2-bok-hold-and-banks", "s3-kr-us-rates-and-fx"),
        tmp_path / "out.json",
        Metered([BOK], "x"),
        WORLD,
        Models(),
        pause=0,
    )
    each = {"calls": 2, "input_tokens": 100, "output_tokens": 10}
    assert [row["usage"] for row in result["results"]] == [each, each]
    assert result["usage"] == {"calls": 4, "input_tokens": 200, "output_tokens": 20}
    assert before == [(item.level, item.propagate, list(item.handlers)) for item in loggers]


class RejectedAfterBilling(Scripted):
    async def answer(
        self,
        question: str,
        evidence: list[Evidence],
        preferences: Preferences,
        repair: bool = False,
    ) -> AnswerDraft:
        logging.getLogger("economy_flow_rag.anthropic_model").info(
            "model_call", extra={"input_tokens": 500, "output_tokens": 50}
        )
        raise GenerationRejected("Claude refused the request")


async def test_usage_of_a_case_interrupted_after_billing_is_not_lost(tmp_path: Path) -> None:
    result = await evaluate_scenarios(
        settings(),
        subset(tmp_path, "s2-bok-hold-and-banks", "s3-kr-us-rates-and-fx"),
        tmp_path / "out.json",
        RejectedAfterBilling([BOK], "x"),
        WORLD,
        Models(),
        pause=0,
    )
    billed = {"calls": 1, "input_tokens": 500, "output_tokens": 50}
    zero = {"calls": 0, "input_tokens": 0, "output_tokens": 0}
    assert [row["usage"] for row in result["results"]] == [billed, zero]
    assert result["usage"] == billed


async def test_without_a_generator_usage_is_zero(tmp_path: Path) -> None:
    result = await evaluate_scenarios(
        settings(),
        subset(tmp_path, "s3-kr-us-rates-and-fx"),
        tmp_path / "out.json",
        None,
        WORLD,
        Only("유지하기로", "환율이 장중"),
        pause=0,
    )
    zero = {"calls": 0, "input_tokens": 0, "output_tokens": 0}
    assert result["results"][0]["usage"] == zero and result["usage"] == zero


async def test_moves_never_use_prices_from_or_after_the_question_day(tmp_path: Path) -> None:
    result = await evaluate_scenarios(
        settings(),
        subset(tmp_path, "s3-kr-us-rates-and-fx"),
        tmp_path / "out.json",
        Scripted([FED], "FOMC는 금리를 유지했다."),
        WORLD,
        Models("The Committee decided"),
        pause=0,
    )
    (row,) = result["results"]
    response = row["turns"][0]["response"]
    as_of = row["as_of"]
    assert [move["horizon"] for move in response["market_moves"]] == [1, 5, 20]
    assert all(
        move["end_date"] is None or move["end_date"] < as_of for move in response["market_moves"]
    )
    assert response["market_moves"][2]["unavailable_reason"] == "not_yet_available"
    assert "2026-03-03" not in response["answer"]
