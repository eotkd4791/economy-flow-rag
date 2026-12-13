import json
from datetime import date
from pathlib import Path

import pytest
from economy import FakeModels, document

from economy_flow_rag.database import migrate
from economy_flow_rag.document_ingestion import publish_document
from economy_flow_rag.documents import DocumentInput, Instrument
from economy_flow_rag.evaluation import evaluate, ranking_keys
from economy_flow_rag.inference import InferenceError
from economy_flow_rag.settings import Settings

ROOT = Path(__file__).parents[1]
CASES = json.loads((ROOT / "data/evaluation-economy.json").read_text())
CORPUS = json.loads((ROOT / "tests/fixtures/economy/evaluation/corpus.json").read_text())


def corpus_documents() -> list[DocumentInput]:
    return [
        document(
            item["text"],
            **{
                name: item[name]
                for name in (
                    "source_url",
                    "source_type",
                    "provider",
                    "language",
                    "title",
                    "publisher",
                )
            },
            published_at=date.fromisoformat(item["published_at"]),
            instruments=[
                Instrument.model_validate(
                    {"market": key.split(":")[0], "symbol": key.split(":")[1]}
                )
                for key in item["instruments"]
            ],
        )
        for item in CORPUS
    ]


class Models(FakeModels):
    down = False

    async def embed_query(self, text: str) -> list[float]:
        if self.down:
            raise InferenceError("Local inference is unavailable")
        return await super().embed_query(text)

    async def health(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None


def test_every_source_type_has_two_cases() -> None:
    assert len(CASES) >= 14
    types = {item["source_url"]: item["source_type"] for item in CORPUS}
    covered = [types[case["expected"][0]["source_url"]] for case in CASES if case["expected"]]
    assert all(covered.count(kind) >= 2 for kind in set(types.values()))
    assert len(set(types.values())) == 6
    scenarios = [case["scenario"] for case in CASES]
    assert scenarios.count("cross_language_en_ko") >= 2
    assert scenarios.count("cross_language_ko_en") >= 2


async def test_expected_sources_exist_and_filters_keep_them(
    empty_schema: str, tmp_path: Path
) -> None:
    await migrate(empty_schema)
    for item in corpus_documents():
        await publish_document(empty_schema, Models(), item)
    fixture = tmp_path / "cases.json"
    positive = [case for case in CASES if case.get("source_types") or case.get("instrument")]
    fixture.write_text(json.dumps(positive))

    class Everything(Models):
        async def rerank(self, query: str, documents: list[str]) -> list[tuple[int, float]]:
            return [(index, 1.0) for index in range(len(documents))]

    settings = Settings(database_url=empty_schema)
    result = await evaluate(settings, fixture, tmp_path / "out.json", search_inference=Everything())
    assert result["measurement_status"] == "measured" and not result["live_gemini"]
    assert all(
        row["recall_at_5"] == 1 for row in result["results"] if row["recall_at_5"] is not None
    )


async def test_missing_model_server_is_reported_as_not_measured(
    empty_schema: str, tmp_path: Path
) -> None:
    await migrate(empty_schema)
    models = Models()
    models.down = True
    result = await evaluate(
        Settings(database_url=empty_schema),
        ROOT / "data/evaluation-economy.json",
        tmp_path / "out.json",
        search_inference=models,
    )
    assert result["measurement_status"] == "not_measured" and result["reason"]
    assert result["mean_recall_at_5"] is None and result["mrr"] is None


async def test_expected_evidence_without_content_keys_fails_loudly(empty_schema: str) -> None:
    with pytest.raises(KeyError):
        await ranking_keys(empty_schema, [], [{"source_url": "https://a.test/a", "page": 1}])
