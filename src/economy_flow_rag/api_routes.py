import asyncio
from typing import Annotated, Any
from uuid import UUID

import psycopg
from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse
from starlette.responses import Response

from economy_flow_rag.api_http import authentication_dependency
from economy_flow_rag.api_runtime import Runtime, runtime
from economy_flow_rag.generation import GenerationTimeout
from economy_flow_rag.inference import InferenceError
from economy_flow_rag.models import Answer, MessageInput, Preferences
from economy_flow_rag.relative_dates import seoul_today
from economy_flow_rag.settings import Settings
from economy_flow_rag.workflow_state import serialize_message, serialize_preferences


def register_routes(app: FastAPI, config: Settings) -> None:
    user = authentication_dependency(config)

    @app.get("/health/live")
    async def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready")
    async def ready(service: Annotated[Runtime, Depends(runtime)]) -> Response:
        try:
            async with asyncio.timeout(8):
                async with await psycopg.AsyncConnection.connect(config.database_url) as connection:
                    await connection.execute("SELECT 1 FROM threads LIMIT 1")
                if await service.inference.health():
                    return JSONResponse({"status": "ready"})
        except (psycopg.Error, InferenceError, TimeoutError):
            pass
        return JSONResponse({"status": "not_ready"}, status_code=503)

    @app.post("/threads", status_code=201)
    async def create_thread(
        user_id: Annotated[str, Depends(user)], service: Annotated[Runtime, Depends(runtime)]
    ) -> dict[str, str]:
        return {"id": await service.db.create_thread(user_id)}

    @app.get("/threads/{thread_id}")
    async def get_thread(
        thread_id: UUID,
        user_id: Annotated[str, Depends(user)],
        service: Annotated[Runtime, Depends(runtime)],
    ) -> dict[str, Any]:
        await service.db.owns(thread_id, user_id)
        snapshot = await service.graph.aget_state({"configurable": {"thread_id": str(thread_id)}})
        return {
            "id": str(thread_id),
            "history": snapshot.values.get("history", []),
            "turns": await service.db.turns(thread_id),
        }

    @app.delete("/threads/{thread_id}", status_code=204)
    async def delete_thread(
        thread_id: UUID,
        user_id: Annotated[str, Depends(user)],
        service: Annotated[Runtime, Depends(runtime)],
    ) -> Response:
        async with service.db.thread_lock(thread_id, user_id):
            await service.saver.adelete_thread(str(thread_id))
            await service.db.delete_thread(str(thread_id))
        return Response(status_code=204)

    @app.post(
        "/threads/{thread_id}/messages", response_model=Answer, response_model_exclude_unset=True
    )
    async def message(
        thread_id: UUID,
        body: MessageInput,
        user_id: Annotated[str, Depends(user)],
        service: Annotated[Runtime, Depends(runtime)],
    ) -> dict[str, Any]:
        identifier = str(thread_id)
        async with service.db.thread_lock(identifier, user_id):
            existing = await service.db.claim_request(identifier, body)
            if existing:
                return existing
            try:
                async with asyncio.timeout(120):
                    result = await service.graph.ainvoke(
                        {
                            "question": body.question,
                            "as_of": seoul_today().isoformat(),
                            "message": serialize_message(body),
                            "preferences": serialize_preferences(
                                await service.db.preferences(user_id)
                            ),
                        },
                        {"configurable": {"thread_id": identifier}},
                        durability="sync",
                    )
                response: dict[str, Any] = dict(result["response"])
                await service.db.complete_request(identifier, body.request_id, response)
                return response
            except TimeoutError as error:
                raise GenerationTimeout("Turn deadline exceeded") from error

    @app.get("/preferences")
    async def get_preferences(
        user_id: Annotated[str, Depends(user)], service: Annotated[Runtime, Depends(runtime)]
    ) -> Preferences:
        return await service.db.preferences(user_id)

    @app.put("/preferences")
    async def put_preferences(
        preference: Preferences,
        user_id: Annotated[str, Depends(user)],
        service: Annotated[Runtime, Depends(runtime)],
    ) -> Preferences:
        return await service.db.save_preferences(user_id, preference)

    @app.delete("/preferences", status_code=204)
    async def delete_preferences(
        user_id: Annotated[str, Depends(user)], service: Annotated[Runtime, Depends(runtime)]
    ) -> Response:
        await service.db.delete_preferences(user_id)
        return Response(status_code=204)
