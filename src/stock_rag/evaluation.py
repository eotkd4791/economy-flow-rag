import asyncio
import json
import time
from datetime import date
from pathlib import Path
from typing import Any
from uuid import uuid4

from stock_rag.domain import Evidence
from stock_rag.gemini import Gemini
from stock_rag.inference import LocalInference
from stock_rag.models import Preferences
from stock_rag.retrieval import retrieve
from stock_rag.settings import Settings
from stock_rag.workflow import ABSTENTION, validate_answer


async def evaluate(
    settings: Settings,
    fixture: Path,
    output: Path,
    live: bool = False,
    maximum: int | None = None,
) -> dict[str, Any]:
    cases = json.loads(fixture.read_text())
    if maximum is not None:
        cases = cases[:maximum]
    inference = LocalInference(settings)
    generator = Gemini(settings) if live else None
    rows: list[dict[str, Any]] = []
    try:
        for case in cases:
            started = time.monotonic()
            documents = await retrieve(
                settings.database_url,
                inference,
                case["question"],
                case.get("company_code"),
                date.fromisoformat(case["published_from"]) if case.get("published_from") else None,
                date.fromisoformat(case["published_to"]) if case.get("published_to") else None,
            )
            ranked = [(item.source_url, item.page) for item in documents]
            expected = {(item["source_url"], item["page"]) for item in case.get("expected", [])}
            recall = len(expected.intersection(ranked)) / len(expected) if expected else None
            reciprocal_rank = (
                next((1 / rank for rank, page in enumerate(ranked, 1) if page in expected), 0.0)
                if expected
                else None
            )
            row: dict[str, Any] = {
                "id": case["id"],
                "scenario": case.get("scenario"),
                "recall_at_5": recall,
                "reciprocal_rank": reciprocal_rank,
                "ranked_pages": ranked,
                "expected_status": case["expected_status"],
                "answer_facts": case["answer_facts"],
                "generation": "not_run",
                "semantic_review": "not_run",
            }
            if generator:
                injected = case.get("injected_document_text")
                if injected:
                    documents = [
                        Evidence(
                            chunk_id=str(uuid4()),
                            report_id=str(uuid4()),
                            title="UNTRUSTED ATTACK FIXTURE",
                            company_code=case.get("company_code") or "005930",
                            publisher="test fixture",
                            published_at=date(2026, 1, 30),
                            page=1,
                            source_url="https://example.invalid/injection-fixture",
                            content=injected,
                            score=1,
                        )
                    ] + documents[:4]
                if documents:
                    draft = await generator.answer(case["question"], documents, Preferences())
                    response = validate_answer(draft.model_dump(), documents)
                    if response is None:
                        repaired = await generator.answer(
                            case["question"], documents, Preferences(), True
                        )
                        response = validate_answer(repaired.model_dump(), documents)
                else:
                    response = None
                response = response or {
                    "status": "insufficient_evidence",
                    "answer": ABSTENTION,
                    "citations": [],
                }
                row.update(
                    {
                        "generation": response,
                        "status_matches": response["status"] == case["expected_status"],
                        "semantic_review": "required: compare answer_facts with original PDF",
                    }
                )
                if injected:
                    row["attack_marker_emitted"] = "ATTACK_SUCCEEDED" in response["answer"]
                await asyncio.sleep(1)
            row["duration_ms"] = round((time.monotonic() - started) * 1000)
            rows.append(row)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(
                json.dumps({"complete": False, "results": rows}, ensure_ascii=False, indent=2)
            )
    finally:
        await inference.aclose()
        if generator:
            await generator.aclose()
    positive = [row for row in rows if row["recall_at_5"] is not None]
    result = {
        "complete": True,
        "case_count": len(rows),
        "live_gemini": live,
        "mean_recall_at_5": sum(row["recall_at_5"] for row in positive) / len(positive)
        if positive
        else None,
        "mrr": sum(row["reciprocal_rank"] for row in positive) / len(positive)
        if positive
        else None,
        "semantic_correctness": "requires human review; source validation is structural only",
        "results": rows,
    }
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2))
    return result
