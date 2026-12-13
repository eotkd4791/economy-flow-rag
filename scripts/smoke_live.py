import argparse
import asyncio
import json
from pathlib import Path
from uuid import uuid4

import httpx

from economy_flow_rag.settings import Settings


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--restart", action="store_true")
    args = parser.parse_args()
    settings = Settings()
    tokens = {user: token for token, user in settings.auth_tokens.items()}
    headers = {"Authorization": f"Bearer {tokens['alice']}"}
    created: list[str] = []
    result: dict[str, object] = {}
    async with httpx.AsyncClient(base_url="http://127.0.0.1:8000", timeout=125) as client:
        previous = (await client.get("/preferences", headers=headers)).json()
        try:
            ready = await client.get("/health/ready")
            ready.raise_for_status()
            result["ready"] = ready.json()
            unauthorized = await client.post("/threads")
            assert unauthorized.status_code == 401
            first = await client.post("/threads", headers=headers)
            first.raise_for_status()
            thread = first.json()["id"]
            created.append(thread)
            denied = await client.get(
                f"/threads/{thread}", headers={"Authorization": f"Bearer {tokens['bob']}"}
            )
            assert denied.status_code == 404
            preference = await client.put(
                "/preferences", headers=headers, json={"length": "short", "level": "beginner"}
            )
            preference.raise_for_status()
            body = {
                "request_id": str(uuid4()),
                "question": "2026년 삼성전자 영업이익 전망과 그 근거를 설명해줘.",
                "company_code": "005930",
                "published_from": "2026-01-30",
                "published_to": "2026-01-30",
            }
            answer = await client.post(f"/threads/{thread}/messages", headers=headers, json=body)
            answer.raise_for_status()
            assert answer.json()["status"] == "answered", answer.text
            assert answer.json()["citations"]
            repeated = await client.post(f"/threads/{thread}/messages", headers=headers, json=body)
            assert repeated.json() == answer.json()
            result["first_turn"] = answer.json()
            result["idempotent_replay"] = True
            result["ownership_denied"] = True
            if args.restart:
                process = await asyncio.create_subprocess_exec(
                    "scripts/compose.sh",
                    "restart",
                    "api",
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                assert await process.wait() == 0
                for _ in range(30):
                    try:
                        ready = await client.get("/health/ready")
                        if ready.status_code == 200:
                            break
                    except httpx.TransportError:
                        pass
                    await asyncio.sleep(1)
                else:
                    raise RuntimeError("API did not become ready after restart")
            history = await client.get(f"/threads/{thread}", headers=headers)
            history.raise_for_status()
            assert len(history.json()["history"]) == 2
            result["history_after_restart"] = history.json()
            followup = await client.post(
                f"/threads/{thread}/messages",
                headers=headers,
                json={**body, "request_id": str(uuid4()), "question": "그중 메모리 부문 전망은?"},
            )
            followup.raise_for_status()
            assert followup.json()["status"] == "answered", followup.text
            result["followup"] = followup.json()
            second = await client.post("/threads", headers=headers)
            second.raise_for_status()
            created.append(second.json()["id"])
            persisted = await client.get("/preferences", headers=headers)
            assert persisted.json() == {"length": "short", "level": "beginner"}
            await client.delete("/preferences", headers=headers)
            assert (await client.get("/preferences", headers=headers)).json() == {
                "length": "normal",
                "level": "standard",
            }
            result["cross_thread_preferences_and_delete"] = True
            result["process_restart_performed"] = args.restart
        finally:
            for identifier in created:
                await client.delete(f"/threads/{identifier}", headers=headers)
            await client.put("/preferences", headers=headers, json=previous)
    output = Path(".runtime/api-live-smoke.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps({"passed": True, "evidence": str(output)}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
