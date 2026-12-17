import json
from datetime import date

import pytest
from pydantic import SecretStr, ValidationError

from economy_flow_rag.domain import Evidence, HistoryMessage
from economy_flow_rag.gemini import Gemini
from economy_flow_rag.generation import (
    GenerationError,
    ModelGenerator,
    ResponseModel,
    StructuredModel,
)
from economy_flow_rag.generation_factory import (
    build_generator,
    generation_key_error,
    generation_model,
    generator_model,
    generator_name,
)
from economy_flow_rag.models import (
    EventSelection,
    Preferences,
    ReferencedAnswer,
    ResolvedQuestion,
)
from economy_flow_rag.settings import Settings


class FakeModel:
    """A StructuredModel with no SDK behind it; proves the generator needs nothing else."""

    def __init__(self, reply: dict[str, object]):
        self.reply = reply
        self.calls: list[tuple[str, str, str, int]] = []
        self.closed = False

    async def structured(
        self,
        system: str,
        content: str,
        schema: type[ResponseModel],
        max_tokens: int,
    ) -> ResponseModel:
        self.calls.append((system, content, schema.__name__, max_tokens))
        return schema.model_validate(self.reply)

    async def aclose(self) -> None:
        self.closed = True


def source() -> Evidence:
    return Evidence(
        chunk_id="source",
        report_id="report",
        title="리포트",
        company_code="005930",
        publisher="예시기관",
        published_at=date(2026, 1, 30),
        page=1,
        source_url="https://example.org/sample.pdf",
        content="2026년 영업이익은\n168조원으로 전망한다.",
    )


def answer_reply(index: int) -> dict[str, object]:
    return {
        "status": "answered",
        "answer": "영업이익 전망입니다.",
        "citations": [{"chunk_id": "source", "quote_index": index}],
    }


async def test_quote_is_resolved_from_original_text_instead_of_generated_copy() -> None:
    model: StructuredModel = FakeModel(answer_reply(0))
    result = await ModelGenerator(model).answer("전망은?", [source()], Preferences())
    assert result.citations[0].quote == "2026년 영업이익은 168조원으로 전망한다."
    assert result.citations[0].chunk_id == "source"


async def test_unavailable_quote_index_is_a_generation_error() -> None:
    generator = ModelGenerator(FakeModel(answer_reply(29)))
    with pytest.raises(GenerationError, match="Gemini selected an unavailable source reference"):
        await generator.answer("전망은?", [source()], Preferences())


async def test_answer_sends_quote_options_and_repair_notice() -> None:
    model = FakeModel(answer_reply(0))
    await ModelGenerator(model).answer("전망은?", [source()], Preferences(), repair=True)
    system, content, schema, _ = model.calls[0]
    assert schema == ReferencedAnswer.__name__
    assert "failed source validation" in system
    assert json.loads(content)["excerpts"][0]["quote_options"][0]["quote_index"] == 0


async def test_resolve_skips_the_model_without_history_and_uses_it_with_history() -> None:
    model = FakeModel({"query": "삼성전자 영업이익"})
    generator = ModelGenerator(model)
    assert await generator.resolve("그 이유는?", []) == "그 이유는?"
    assert model.calls == []
    history: list[HistoryMessage] = [{"role": "user", "content": "삼성전자"}]
    assert await generator.resolve("그 이유는?", history) == "삼성전자 영업이익"
    assert model.calls[0][2] == ResolvedQuestion.__name__


async def test_aclose_reaches_the_model() -> None:
    model = FakeModel({})
    await ModelGenerator(model).aclose()
    assert model.closed


async def test_factory_builds_the_gemini_backed_generator() -> None:
    settings = Settings(gemini_model="model-x")
    generator = build_generator(settings)
    try:
        assert isinstance(generator.model, Gemini)
        assert generator_name(generator) == "Gemini"
        assert generator_model(settings, generator) == "model-x"
        assert generator_model(settings, None) is None
    finally:
        await generator.aclose()


def test_generator_model_is_none_for_a_non_gemini_model() -> None:
    assert generator_model(Settings(), ModelGenerator(FakeModel({}))) is None


async def test_generation_model_names_the_model_of_each_provider() -> None:
    settings = Settings(gemini_model="gem-x", anthropic_model="claude-x")
    gemini = build_generator(settings)
    claude = build_generator(settings.model_copy(update={"generation_provider": "anthropic"}))
    try:
        assert generation_model(settings, gemini) == "gem-x"
        assert generation_model(settings, claude) == "claude-x"
        assert generator_model(settings, claude) is None
        assert generation_model(settings, ModelGenerator(FakeModel({}))) is None
        assert generation_model(settings, None) is None
    finally:
        await gemini.aclose()
        await claude.aclose()


def test_provider_is_selected_by_setting_and_unknown_values_are_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GENERATION_PROVIDER", "gemini")
    assert Settings().generation_provider == "gemini"
    monkeypatch.setenv("GENERATION_PROVIDER", "anthropic")
    assert Settings().generation_provider == "anthropic"
    monkeypatch.setenv("GENERATION_PROVIDER", "other")
    with pytest.raises(ValidationError):
        Settings()


def test_key_check_follows_the_selected_provider() -> None:
    assert generation_key_error(Settings(gemini_api_key=SecretStr(""))) is not None
    assert generation_key_error(Settings(gemini_api_key=SecretStr("k"))) is None


async def test_select_events_sends_the_question_and_labels() -> None:
    model = FakeModel({"event_ids": ["fomc"]})
    events = {"fomc": "FOMC 금리 동결 (2026-01-29)", "bok": "한국은행 기준금리 동결 (2026-01-15)"}
    assert await ModelGenerator(model).select_events("FOMC 뒤 반도체주는?", events) == ["fomc"]
    _, content, schema, _ = model.calls[0]
    assert schema == EventSelection.__name__
    assert json.loads(content) == {"question": "FOMC 뒤 반도체주는?", "events": events}
