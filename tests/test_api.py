import asyncio
import json
import os
from collections.abc import AsyncIterator
from datetime import date
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import sql
from psycopg.conninfo import make_conninfo

from economy_flow_rag import api_routes
from economy_flow_rag.api import create_app
from economy_flow_rag.database import Database, migrate, request_hash
from economy_flow_rag.domain import HistoryMessage
from economy_flow_rag.generation import GenerationError
from economy_flow_rag.inference import InferenceTimeout, LocalInference
from economy_flow_rag.interfaces import RuntimeInference
from economy_flow_rag.models import AnswerDraft, CitationDraft, MessageInput, Preferences
from economy_flow_rag.retrieval import Evidence
from economy_flow_rag.settings import Settings

ALICE = "alice-test-token-0000000000000000"
BOB = "bob-test-token-000000000000000000"


class ControlledGenerator:
    def __init__(self) -> None:
        self.seen_preferences: list[Preferences] = []
        self.seen_history: list[list[HistoryMessage]] = []
        self.fail = False
        self.pause = False
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0

    async def select_events(self, question: str, events: dict[str, str]) -> list[str]:
        return []

    async def resolve(self, question: str, history: list[HistoryMessage]) -> str:
        self.seen_history.append(history)
        return question

    async def answer(
        self,
        question: str,
        evidence: list[Evidence],
        preferences: Preferences,
        repair: bool = False,
    ) -> AnswerDraft:
        self.calls += 1
        self.seen_preferences.append(preferences)
        self.entered.set()
        if self.pause:
            await self.release.wait()
        if self.fail:
            raise GenerationError("simulated quota failure")
        return AnswerDraft(
            status="answered",
            answer=f"리포트 전망입니다. [{evidence[0].chunk_id}]",
            citations=[CitationDraft(chunk_id=evidence[0].chunk_id, quote="영업이익 168조원")],
        )


async def fixed_retriever(query: str, message: MessageInput, as_of: date) -> list[Evidence]:
    return [
        Evidence(
            chunk_id="source-chunk",
            report_id="report-one",
            title="실적 분석",
            company_code="005930",
            publisher="예시기관",
            published_at=date(2026, 1, 30),
            page=1,
            source_url="https://example.org/sample.pdf",
            content="2026년 영업이익 168조원으로 전망한다.",
        )
    ]


@pytest.fixture
async def configured() -> AsyncIterator[Settings]:
    dsn = os.environ.get("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("TEST_DATABASE_URL is required for real PostgreSQL API integration")
    name = "api_test_" + uuid4().hex
    async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
        await conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
    target = make_conninfo(dsn, options=f"-c search_path={name},public")
    try:
        await migrate(target)
        async with AsyncPostgresSaver.from_conn_string(target) as saver:
            await saver.setup()
        yield Settings(database_url=target, auth_tokens={ALICE: "alice", BOB: "bob"})
    finally:
        async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
            await conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name)))


async def client_for(
    settings: Settings, generator: ControlledGenerator, inference: RuntimeInference | None = None
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(
        settings,
        generator=generator,
        inference=inference or LocalInference(settings),
        retriever=fixed_retriever,
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {ALICE}"},
        ) as client:
            yield client


async def test_ownership_preferences_idempotency_and_restart(configured: Settings) -> None:
    generator = ControlledGenerator()
    thread = ""
    async for client in client_for(configured, generator):
        assert (await client.post("/threads", headers={"Authorization": ""})).status_code == 401
        thread = (await client.post("/threads")).json()["id"]
        path = f"/threads/{thread}"
        for method in (client.get, client.delete):
            assert (
                await method(path, headers={"Authorization": f"Bearer {BOB}"})
            ).status_code == 404
        await client.put("/preferences", json={"length": "short", "level": "beginner"})
        body = {"request_id": str(uuid4()), "question": "전망은?"}
        first = await client.post(path + "/messages", json=body)
        assert first.status_code == 200, first.text
        assert first.json()["citations"][0]["page"] == 1
        again = await client.post(path + "/messages", json=body)
        assert again.json() == first.json()
        assert generator.calls == 1
        changed = {**body, "question": "다른 질문"}
        assert (await client.post(path + "/messages", json=changed)).status_code == 409
        bob_read = await client.get("/preferences", headers={"Authorization": f"Bearer {BOB}"})
        assert bob_read.json() == {"length": "normal", "level": "standard"}
    async for client in client_for(configured, generator):
        history = (await client.get(f"/threads/{thread}")).json()["history"]
        assert len(history) == 2
        result = await client.post(
            f"/threads/{thread}/messages",
            json={"request_id": str(uuid4()), "question": "그 이유는?"},
        )
        assert result.status_code == 200
        assert generator.seen_history[-1][0]["content"] == "전망은?"
        assert generator.seen_preferences[-1] == Preferences(length="short", level="beginner")
        await client.put("/preferences", json={"length": "detailed", "level": "standard"})
        assert (await client.get("/preferences")).json()["length"] == "detailed"
        await client.delete("/preferences")
        assert (await client.get("/preferences")).json() == Preferences().model_dump()
        await client.delete(f"/threads/{thread}")
        assert (await client.get(f"/threads/{thread}")).status_code == 404
        async with AsyncPostgresSaver.from_conn_string(configured.database_url) as saver:
            assert await saver.aget_tuple({"configurable": {"thread_id": thread}}) is None


async def test_concurrent_turn_rejected(configured: Settings) -> None:
    generator = ControlledGenerator()
    generator.pause = True
    async for client in client_for(configured, generator):
        thread = (await client.post("/threads")).json()["id"]
        path = f"/threads/{thread}/messages"
        first = asyncio.create_task(
            client.post(path, json={"request_id": str(uuid4()), "question": "전망은?"})
        )
        await asyncio.wait_for(generator.entered.wait(), 5)
        duplicate = await client.post(path, json={"request_id": str(uuid4()), "question": "다음"})
        assert duplicate.status_code == 409
        generator.release.set()
        assert (await first).status_code == 200


async def test_model_failure_is_service_error_and_recoverable(configured: Settings) -> None:
    generator = ControlledGenerator()
    generator.fail = True
    async for client in client_for(configured, generator):
        thread = (await client.post("/threads")).json()["id"]
        request_id = uuid4()
        body = {"request_id": str(request_id), "question": "전망은?"}
        first = await client.post(f"/threads/{thread}/messages", json=body)
        assert first.status_code == 503
        assert first.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
        assert (await client.post(f"/threads/{thread}/messages", json=body)).status_code == 409
        db = Database(configured.database_url)
        async with db.thread_lock(thread, "alice"):
            assert (
                await db.recover_request(thread, request_id, None) == "cleared_for_explicit_retry"
            )
        generator.fail = False
        assert (await client.post(f"/threads/{thread}/messages", json=body)).status_code == 200


async def test_unresolved_turn_blocks_new_request_ids(configured: Settings) -> None:
    generator = ControlledGenerator()
    generator.fail = True
    async for client in client_for(configured, generator):
        thread = (await client.post("/threads")).json()["id"]
        first = await client.post(
            f"/threads/{thread}/messages",
            json={"request_id": str(uuid4()), "question": "실패할 질문"},
        )
        assert first.status_code == 503
        generator.fail = False
        new_turn = await client.post(
            f"/threads/{thread}/messages", json={"request_id": str(uuid4()), "question": "새 질문"}
        )
        assert new_turn.status_code == 409
        assert generator.calls == 1


async def test_checkpoint_recovers_response_without_regenerating(
    configured: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    generator = ControlledGenerator()
    complete = Database.complete_request

    async def unavailable(*args: object, **kwargs: object) -> None:
        raise psycopg.OperationalError("injected result-store failure")

    async for client in client_for(configured, generator):
        thread = (await client.post("/threads")).json()["id"]
        request = uuid4()
        body = {"request_id": str(request), "question": "전망은?"}
        monkeypatch.setattr(Database, "complete_request", unavailable)
        assert (await client.post(f"/threads/{thread}/messages", json=body)).status_code == 503
        monkeypatch.setattr(Database, "complete_request", complete)
        next_body = {"request_id": str(uuid4()), "question": "그 이유는?"}
        assert (await client.post(f"/threads/{thread}/messages", json=next_body)).status_code == 409
        db = Database(configured.database_url)
        async with db.thread_lock(thread, "alice"):
            async with AsyncPostgresSaver.from_conn_string(configured.database_url) as saver:
                checkpoint = await saver.aget_tuple({"configurable": {"thread_id": thread}})
                assert checkpoint is not None
                values = checkpoint.checkpoint["channel_values"]
                assert values["completed_request"] == str(request)
                assert await db.recover_request(thread, request, values["response"]) == (
                    "completed_from_checkpoint"
                )
        replay = await client.post(f"/threads/{thread}/messages", json=body)
        assert replay.status_code == 200
        assert generator.calls == 1
        assert (await client.post(f"/threads/{thread}/messages", json=next_body)).status_code == 200
        assert generator.calls == 2


async def test_turn_passes_the_seoul_date_as_the_reference_date(
    configured: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api_routes, "seoul_today", lambda: date(2026, 2, 3))
    seen: list[date] = []

    async def recording(query: str, message: MessageInput, as_of: date) -> list[Evidence]:
        seen.append(as_of)
        return await fixed_retriever(query, message, as_of)

    app = create_app(
        configured,
        generator=ControlledGenerator(),
        inference=LocalInference(configured),
        retriever=recording,
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {ALICE}"},
        ) as client:
            thread = (await client.post("/threads")).json()["id"]
            body = {"request_id": str(uuid4()), "question": "어제 공시"}
            assert (await client.post(f"/threads/{thread}/messages", json=body)).status_code == 200
    assert seen == [date(2026, 2, 3)]


async def test_legacy_checkpoint_state_remains_readable(configured: Settings) -> None:
    generator = ControlledGenerator()
    app = create_app(
        configured,
        generator=generator,
        inference=LocalInference(configured),
        retriever=fixed_retriever,
    )
    legacy = json.loads((Path(__file__).parent / "fixtures/legacy-turn.json").read_text())
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {ALICE}"},
        ) as client:
            thread = (await client.post("/threads")).json()["id"]
            graph = app.state.runtime.graph
            config = {"configurable": {"thread_id": thread}}
            await graph.aupdate_state(config, legacy, as_node="validate")
            snapshot = await graph.aget_state(config)
            assert snapshot.values == legacy
            response = await client.post(
                f"/threads/{thread}/messages",
                json={"request_id": str(uuid4()), "question": "새 질문"},
            )
            assert response.status_code == 200
            assert set(response.json()) == {"status", "answer", "citations", "request_id"}
            assert generator.seen_history[-1] == legacy["history"]


def test_openapi_matches_published_contract() -> None:
    expected = json.loads((Path(__file__).parents[1] / "docs/openapi.json").read_text())
    assert create_app(Settings()).openapi() == expected


@pytest.mark.parametrize(
    ("method", "path", "authorization", "body", "status", "code", "message"),
    [
        ("POST", "/threads", "", None, 401, "UNAUTHORIZED", "Authentication required"),
        (
            "POST",
            "/threads",
            f"Basic {ALICE}",
            None,
            401,
            "UNAUTHORIZED",
            "Authentication required",
        ),
        (
            "GET",
            "/threads/not-a-uuid",
            f"Bearer {ALICE}",
            None,
            422,
            "INVALID_INPUT",
            "Request validation failed",
        ),
        (
            "PUT",
            "/preferences",
            f"Bearer {ALICE}",
            {"length": "unsupported"},
            422,
            "INVALID_INPUT",
            "Request validation failed",
        ),
        (
            "GET",
            "/threads/00000000-0000-0000-0000-000000000001",
            f"Bearer {ALICE}",
            None,
            404,
            "NOT_FOUND",
            "Thread not found",
        ),
        (
            "GET",
            "/unknown",
            "",
            None,
            404,
            "HTTP_ERROR",
            "Request could not be completed",
        ),
    ],
)
async def test_http_errors_include_matching_request_id(
    configured: Settings,
    method: str,
    path: str,
    authorization: str,
    body: dict[str, str] | None,
    status: int,
    code: str,
    message: str,
) -> None:
    async for client in client_for(configured, ControlledGenerator()):
        response = await client.request(
            method, path, headers={"Authorization": authorization}, json=body
        )
        assert response.status_code == status
        request_id = response.headers["X-Request-ID"]
        assert str(UUID(request_id)) == request_id
        assert response.json() == {
            "error": {"code": code, "message": message},
            "request_id": request_id,
        }


async def test_health_is_anonymous_and_tracks_inference_readiness(
    configured: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    available = True

    async def health(self: LocalInference) -> bool:
        return available

    monkeypatch.setattr(LocalInference, "health", health)
    async for client in client_for(configured, ControlledGenerator()):
        live = await client.get("/health/live", headers={"Authorization": ""})
        assert live.status_code == 200
        assert live.json() == {"status": "ok"}
        ready = await client.get("/health/ready", headers={"Authorization": ""})
        assert ready.status_code == 200
        assert ready.json() == {"status": "ready"}
        available = False
        unavailable = await client.get("/health/ready", headers={"Authorization": ""})
        assert unavailable.status_code == 503
        assert unavailable.json() == {"status": "not_ready"}


async def test_runtime_inference_fake_needs_no_document_embedding(configured: Settings) -> None:
    class MinimalRuntime:
        def __init__(self) -> None:
            self.closed = False

        @property
        def fingerprint(self) -> str:
            return "runtime-fake-v1"

        async def embed_query(self, text: str) -> list[float]:
            return [1.0]

        async def rerank(self, query: str, documents: list[str]) -> list[tuple[int, float]]:
            return []

        async def health(self) -> bool:
            return True

        async def aclose(self) -> None:
            self.closed = True

    inference = MinimalRuntime()
    async for client in client_for(configured, ControlledGenerator(), inference):
        response = await client.get("/health/ready", headers={"Authorization": ""})
        assert response.status_code == 200
        assert response.json() == {"status": "ready"}
    assert inference.closed


async def test_app_auth_is_isolated_and_inference_closes_on_shutdown(configured: Settings) -> None:
    alice_settings = configured.model_copy(update={"auth_tokens": {ALICE: "alice"}})
    bob_settings = configured.model_copy(update={"auth_tokens": {BOB: "bob"}})
    alice_inference = LocalInference(alice_settings)
    bob_inference = LocalInference(bob_settings)
    alice_app = create_app(alice_settings, ControlledGenerator(), alice_inference, fixed_retriever)
    bob_app = create_app(bob_settings, ControlledGenerator(), bob_inference, fixed_retriever)
    async with alice_app.router.lifespan_context(alice_app):
        async with bob_app.router.lifespan_context(bob_app):
            async with (
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=alice_app), base_url="http://alice"
                ) as alice_client,
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=bob_app), base_url="http://bob"
                ) as bob_client,
            ):
                for client, accepted, rejected in (
                    (alice_client, ALICE, BOB),
                    (bob_client, BOB, ALICE),
                ):
                    assert (
                        await client.post(
                            "/threads", headers={"Authorization": f"bEaReR {accepted}"}
                        )
                    ).status_code == 201
                    assert (
                        await client.post(
                            "/threads", headers={"Authorization": f"Bearer {rejected}"}
                        )
                    ).status_code == 401
            assert not alice_inference.client.is_closed
            assert not bob_inference.client.is_closed
        assert bob_inference.client.is_closed
        assert not alice_inference.client.is_closed
    assert alice_inference.client.is_closed


async def test_inference_timeout_has_sanitized_gateway_error(configured: Settings) -> None:
    async def unavailable(query: str, message: MessageInput, as_of: date) -> list[Evidence]:
        raise InferenceTimeout("private dependency details")

    app = create_app(configured, ControlledGenerator(), LocalInference(configured), unavailable)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {ALICE}"},
        ) as client:
            thread = (await client.post("/threads")).json()["id"]
            response = await client.post(
                f"/threads/{thread}/messages",
                json={"request_id": str(uuid4()), "question": "전망은?"},
            )
            assert response.status_code == 504
            assert response.json() == {
                "error": {
                    "code": "DEPENDENCY_UNAVAILABLE",
                    "message": "Model service is unavailable",
                },
                "request_id": response.headers["X-Request-ID"],
            }


async def test_filters_keep_old_retry_hashes_and_conflict_on_change(configured: Settings) -> None:
    identifier = uuid4()
    original = (
        f'{{"request_id":"{identifier}","question":"전망은?","company_code":null,'
        '"published_from":null,"published_to":null}'
    )
    plain = MessageInput(request_id=identifier, question="전망은?")
    assert request_hash(plain) == sha256(original.encode()).hexdigest()
    generator = ControlledGenerator()
    async for client in client_for(configured, generator):
        path = f"/threads/{(await client.post('/threads')).json()['id']}/messages"
        body = {"request_id": str(uuid4()), "question": "전망은?", "instrument": "KRX:005930"}
        first = await client.post(path, json=body)
        assert first.status_code == 200, first.text
        assert set(first.json()["citations"][0]) == {
            "chunk_id",
            "report_id",
            "publisher",
            "published_at",
            "page",
            "source_url",
            "quote",
        }
        assert (await client.post(path, json=body)).json() == first.json()
        changed = {**body, "source_types": ["dart"]}
        assert (await client.post(path, json=changed)).status_code == 409
        for invalid in (
            {"company_code": "000660", "instrument": "KRX:005930"},
            {"instrument": "AAPL"},
            {"source_types": ["twitter"]},
        ):
            payload = {"request_id": str(uuid4()), "question": "전망은?", **invalid}
            assert (await client.post(path, json=payload)).status_code == 422


async def test_thread_returns_completed_turns_in_order(configured: Settings) -> None:
    generator = ControlledGenerator()
    async for client in client_for(configured, generator):
        thread = (await client.post("/threads")).json()["id"]
        assert (await client.get(f"/threads/{thread}")).json()["turns"] == []
        ids = [str(uuid4()), str(uuid4())]
        for request_id, question in zip(ids, ("전망은?", "그 이유는?"), strict=True):
            body = {"request_id": request_id, "question": question}
            assert (await client.post(f"/threads/{thread}/messages", json=body)).status_code == 200
        turns = (await client.get(f"/threads/{thread}")).json()["turns"]
        assert [turn["question"] for turn in turns] == ["전망은?", "그 이유는?"]
        assert [turn["request_id"] for turn in turns] == ids
        assert turns[0]["response"]["citations"][0]["chunk_id"] == "source-chunk"
        other = await client.get(f"/threads/{thread}", headers={"Authorization": f"Bearer {BOB}"})
        assert other.status_code == 404


async def test_buy_or_sell_question_is_refused_without_the_model(configured: Settings) -> None:
    generator = ControlledGenerator()
    async for client in client_for(configured, generator):
        thread = (await client.post("/threads")).json()["id"]
        path = f"/threads/{thread}/messages"
        await client.post(path, json={"request_id": str(uuid4()), "question": "전망은?"})
        body = {"request_id": str(uuid4()), "question": "그럼 지금 하이닉스 사야 해?"}
        refused = await client.post(path, json=body)
        assert refused.status_code == 200, refused.text
        assert refused.json() == {
            "status": "insufficient_evidence",
            "answer": "매수·매도 여부는 제가 결정할 수 없습니다.",
            "citations": [],
            "request_id": body["request_id"],
        }
        assert (await client.post(path, json=body)).json() == refused.json()
        assert generator.calls == 1 and len(generator.seen_history) == 1
        await client.post(path, json={"request_id": str(uuid4()), "question": "그 이유는?"})
        assert [item["content"] for item in generator.seen_history[-1][-2:]] == [
            "그럼 지금 하이닉스 사야 해?",
            "매수·매도 여부는 제가 결정할 수 없습니다.",
        ]
