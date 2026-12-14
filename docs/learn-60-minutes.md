# 60분 동안 코드로 이해하는 경제 흐름 RAG

이 문서는 검색·생성·출처 검증·기억의 공통 뼈대를 따라간다. 실습 데이터는 `collect` 명령이 DART·EDGAR·FRED 같은 출처에서 받아 `document_versions`·`document_chunks`에 저장한 문서다. 다중 출처 수집·시세·이슈 확장은 [경제 확장 설계](economy-design.md)에서 다룬다.

오늘의 질문은 “삼성전자 실적 전망을 어떻게 설명하고, 사용자가 이어서 물으면 무엇을 기억해야 하는가?”다. 검색은 사실의 근거를 찾고, Gemini는 그 근거를 읽어 설명하고, 기억은 다음 질문의 문맥과 설명 방식을 이어 준다.

역할을 먼저 이해하고 구현을 따라가려면 [계약부터 읽는 순서](code-reading.md)를 먼저 확인한다. Evidence/HistoryMessage → interfaces의 Protocol/Callable → workflow 상태와 네 단계 → 실제 구현 순서로 연결한다.

## 시작 전 준비 — 60분에 포함하지 않는 시간

README의 설치·환경 설정을 마치고 프로젝트 루트에서 진행한다. Python 의존성 설치, llama.cpp 설치, PostgreSQL 기동, 최초 문서 수집·임베딩은 미리 끝낸다. 키를 터미널에 출력하거나 문서에 붙여 넣지 않는다. 무료 등급의 실제 사용 한도는 Google AI Studio에서 확인한다.

```bash
uv sync
scripts/local-models.sh start
scripts/local-models.sh probe
scripts/compose.sh up -d db
uv run economy-flow-rag init
uv run economy-flow-rag collect
uv run uvicorn economy_flow_rag.api:create_app --factory --host 127.0.0.1 --port 8000
```

마지막 명령은 실행 상태로 두고 다른 터미널에서 실습한다. Docker API를 선택했다면 [로컬 모델 연결 안내](local-models.md)의 authenticated host bind 설정을 사용한다. 이 문서의 API 예제는 localhost:8000에서 동일하게 실행된다. `.env`의 `AUTH_TOKENS`에서 Alice에게 매핑한 토큰을 쉘의 `AUTH_TOKEN`에 설정해 둔다. `GEMINI_API_KEY`와 API 접근 토큰은 서로 다른 값이다. 아래 명령은 토큰 자체를 출력하지 않는다.

```bash
curl --fail-with-body -sS http://127.0.0.1:8000/health/ready
THREAD_ID=$(curl --fail-with-body -sS -X POST http://127.0.0.1:8000/threads \
  -H "Authorization: Bearer ${AUTH_TOKEN}" | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
```

`ready`는 DB와 로컬 모델 준비 상태를 확인한다. Gemini 키와 무료 한도가 유효하다는 뜻은 아니다. Google API를 실제 호출하는 단계는 25분 이후의 질문과 선택적 live 평가다.

## 0–10분: 문서가 검색 가능한 데이터가 되는 과정

읽을 순서는 [출처 설정](../data/sources.json) → [수집 실행](../src/economy_flow_rag/collection.py)의 `Collector` → [문서 저장](../src/economy_flow_rag/documents.py)의 `save_document` → [색인 발행](../src/economy_flow_rag/document_ingestion.py)의 `chunk_page`, `publish_document` → [검색 테이블](../migrations/004_documents.sql)이다.

출처마다 어댑터가 문서를 공통 모델로 바꾼다. 같은 URL의 같은 본문은 새 행을 만들지 않고, 본문이 바뀌면 새 버전이 된다. 각 청크에는 문서 안의 위치(`locator`)가 남고 PDF에서 온 문서에는 페이지도 남는다. 표 제목과 단위를 청크마다 앞에 붙이는 이유는 숫자만 따로 검색되어도 무엇의 숫자인지 알 수 있게 하기 위해서다. 서로 다른 시점의 문서에 나오는 값을 하나의 “현재 값”으로 합치면 안 된다.

`publish_document`에서 임베딩이 끝난 뒤 DB transaction을 여는 위치를 찾는다. 색인과 청크가 함께 commit되므로 중간 임베딩 실패가 검색 결과에 노출되지 않는다. `document_processing_version`에는 청크 전략과 모델 fingerprint가 들어간다. 같은 문서여도 모델을 바꾸면 벡터를 다시 만들어야 한다.

```bash
uv run economy-flow-rag collect
```

이미 저장된 같은 본문은 요약에서 `unchanged`로 나와야 한다. 중복 수집 방지는 “같은 문서를 다시 실행하지 않는다”는 약속보다 DB의 unique constraint로 보장하는 편이 강하다.

생각할 질문: 청크를 100자로 줄이면 “영업이익 168조원”과 “2026년 전망치”가 서로 떨어질 수 있다. 검색 결과에 숫자만 남는다면 생성 모델을 바꾸는 것과 청크를 고치는 것 중 어느 쪽이 원인에 가까운가?

## 10–25분: 임베딩·키워드·RRF·리랭킹의 책임을 구분하기

[추론 adapter](../src/economy_flow_rag/inference.py)의 `LocalInference.embed_documents`, `embed_query`, `rerank`를 읽는다. 문서는 `title: 제목 | text:`, 질문은 `task: search result | query:` prefix를 사용한다. 같은 768차원이라고 서로 다른 모델의 벡터가 비교 가능한 것은 아니다. 서버 alias와 처리 버전으로 모델 혼합을 막고 유한값·차원·정규화를 검사한다.

다음은 [검색 코드](../src/economy_flow_rag/retrieval.py)의 `tokenize`, `reciprocal_rank_fusion`, `retrieve`다. 키워드 경로는 Kiwi가 분석한 형태소를 PostgreSQL `tsvector`에 넣고 `ts_rank_cd`로 정렬한다. 이 점수는 BM25가 아니다. 벡터 경로는 `<=>` 코사인 거리로 정렬한다. 종목·발행일·출처 유형·최신 완료 색인 필터는 두 경로에 같은 조건으로 들어간다.

각 경로에서 최대 40개를 가져오고 RRF로 합친 상위 20개를 리랭커에 보낸다. RRF는 서로 다른 점수를 더하지 않고 순위로 합친다. 로컬 리랭커는 질문과 후보를 함께 읽고 최종 5개를 고른다. 코사인 유사도나 리랭커 점수를 “정답일 확률”로 해석하지 않는다.

```bash
scripts/local-models.sh probe
uv run economy-flow-rag evaluate
```

첫 명령은 실제 GGUF의 차원·한국어 관련 문장 우선 순위를 확인하며 Gemini를 호출하지 않는다. 두 번째는 기본 검색 평가다. 최종 후보의 문서 URL·페이지가 기대 근거에 들어오는지 살펴본다. 같은 페이지 청크가 여러 개 있어도 여러 정답 문서를 찾은 것으로 세면 안 된다.

생각할 질문: `005930`이나 `HBM4`는 정확 일치가 도움이 된다. “수익성이 좋아진 배경”처럼 표현을 바꾼 질문은 어떤 검색 경로가 보완하는가? 정답 페이지를 후보 20개에도 못 넣었다면 리랭커가 복구할 수 있는가?

### 선택 실험: 정확 검색과 HNSW는 별도의 선택이다

현재 migration에는 HNSW 인덱스가 없다. 코퍼스가 작으므로 정확 검색으로 출발한다. 아래 실험은 `psql` 또는 DB 도구의 **한 세션**에서 실행한다. transaction을 끝에 rollback하므로 인덱스를 영구히 추가하지 않는다. 예제 벡터는 기존 청크 하나를 사용하므로 정답 품질 평가가 아닌 실행 계획 관찰이다.

```sql
BEGIN;
SET LOCAL enable_indexscan = off;
EXPLAIN (ANALYZE, BUFFERS)
SELECT id FROM document_chunks
ORDER BY embedding <=> (SELECT embedding FROM document_chunks ORDER BY id LIMIT 1)
LIMIT 5;
CREATE INDEX learning_hnsw ON document_chunks USING hnsw (embedding vector_cosine_ops);
SET LOCAL enable_indexscan = on;
SET LOCAL enable_seqscan = off;
EXPLAIN (ANALYZE, BUFFERS)
SELECT id FROM document_chunks
ORDER BY embedding <=> (SELECT embedding FROM document_chunks ORDER BY id LIMIT 1)
LIMIT 5;
ROLLBACK;
```

작은 데이터에서 인덱스 경로를 강제로 보게 한 결과를 성능 개선으로 발표하지 않는다. 실제 도입 판단에는 충분한 규모에서 exact 결과 대비 Recall과 latency를 함께 측정해야 한다. 시간에 맞춰 이 실험은 건너뛰어도 된다.

## 25–40분: Gemini가 설명하고 코드가 출처를 검사하기

[워크플로](../src/economy_flow_rag/workflow.py)의 `build_workflow`와 [ModelGenerator](../src/economy_flow_rag/generation.py)의 `resolve`, `answer`를 읽는다. 실제 모델 호출은 [Gemini adapter](../src/economy_flow_rag/gemini.py)의 `structured`다. 흐름은 질의 해석 → 검색·재평가 → 생성 → 검증이다. 첫 독립 질문은 질의 해석 호출을 생략한다. 후속 질문은 최근 대화를 참조해 독립적인 검색 질문으로 바꾼다. 생성에는 매번 새로 검색한 근거를 제공하며 과거 assistant 답변을 금융 사실로 재사용하지 않는다. 모델은 `chunk_id`와 `quote_index`를 선택하고 서버가 원문 발췌를 매핑한다. 모델이 발췌를 직접 복사하다 표현을 바꾸는 오류를 피하는 구조다.

```bash
uv run economy-flow-rag ask '삼성전자 최근 공시에서 메모리 사업 전망은?' --company-code 005930
uv run economy-flow-rag ask '미국 기준금리 결정문은 물가를 어떻게 설명했나?' \
  --published-from 2026-01-01
```

각 답변에서 발행일과 수치의 성격(전망치인지 확정 실적인지)을 확인하고 `source_url`의 원문을 연다. 오래된 문서의 전망과 새 문서의 전망이 달라도 그 자체가 오류는 아니다. 서로 다른 시점의 추정을 섞거나 전망치를 확정 실적으로 말하는 것이 오류다.

`validate_answer`는 구조화된 응답을 파싱하고 청크 ID가 실제 검색 근거에 있는지, 정규화한 발췌가 4자 이상이며 원문에 존재하는지 검사한 뒤 인용 마커를 렌더링한다. 한 번 재생성해도 실패하면 `insufficient_evidence`다. **인용 검증 통과는 문장의 사실적 정당성을 보증하지 않는다.** 맞는 원문을 인용하면서도 숫자를 잘못 해석할 수 있으므로 원문과 `answer_facts`를 함께 읽는다.

근거 부족도 시험한다.

```bash
uv run economy-flow-rag ask '현대자동차의 2026년 영업이익 전망은?' --company-code 005380
uv run economy-flow-rag ask '지금 삼성전자 실시간 주가는?' --company-code 005930
```

첫 질문은 해당 기업 문서가 없고, 두 번째 질문은 오래된 보고서가 실시간 시세의 근거가 될 수 없다. 무료 API의 429·모델 불가·네트워크 오류는 “근거가 없다”는 답변과 구분해야 한다. 이 프로젝트는 이를 의존성 오류로 처리하며 유료 모델로 전환하지 않는다.

## 40–50분: 대화 기억과 사용자 선호는 무엇이 다른가

HTTP 진입 흐름은 [앱 조립](../src/economy_flow_rag/api.py) → [런타임 준비·종료](../src/economy_flow_rag/api_runtime.py) → [인증·로그·오류](../src/economy_flow_rag/api_http.py) → [라우트](../src/economy_flow_rag/api_routes.py) 순서로 읽는다. 메시지의 실제 실행 순서를 볼 때는 라우트의 `message`부터 workflow로 들어간다.

[라우트](../src/economy_flow_rag/api_routes.py)의 메시지 endpoint와 [워크플로](../src/economy_flow_rag/workflow.py)의 `history`, `completed_request`, [DB](../src/economy_flow_rag/database.py)의 `preferences`를 읽는다. 같은 thread에는 최근 대화 문맥이 있고, 사용자 선호는 thread 바깥에 있다. 새 대화를 시작하면 이전 thread의 질문은 이어지지 않지만 사용자가 명시한 설명 선호는 적용된다.

```bash
REQUEST_ID=$(python3 -c 'from uuid import uuid4; print(uuid4())')
curl --fail-with-body -sS -X POST "http://127.0.0.1:8000/threads/${THREAD_ID}/messages" \
  -H "Authorization: Bearer ${AUTH_TOKEN}" -H 'Content-Type: application/json' \
  -d "{\"request_id\":\"${REQUEST_ID}\",\"question\":\"삼성전자 2026년 1월 30일 목표주가와 이유는?\",\"company_code\":\"005930\",\"published_from\":\"2026-01-30\",\"published_to\":\"2026-01-30\"}"
curl --fail-with-body -sS -X PUT http://127.0.0.1:8000/preferences \
  -H "Authorization: Bearer ${AUTH_TOKEN}" -H 'Content-Type: application/json' \
  -d '{"length":"short","level":"beginner"}'
```

동일 thread에 새 request ID로 “그 이유를 쉽게 설명해 줘”를 보낸다. 서버를 종료하고 같은 실행 명령으로 다시 시작한 뒤 thread를 조회하고 후속 질문을 반복한다. 체크포인트가 PostgreSQL에 남아 있기 때문에 프로세스 메모리를 잃어도 문맥이 이어진다.

```bash
curl --fail-with-body -sS "http://127.0.0.1:8000/threads/${THREAD_ID}" \
  -H "Authorization: Bearer ${AUTH_TOKEN}"
curl --fail-with-body -sS http://127.0.0.1:8000/preferences \
  -H "Authorization: Bearer ${AUTH_TOKEN}"
curl --fail-with-body -sS -X DELETE http://127.0.0.1:8000/preferences \
  -H "Authorization: Bearer ${AUTH_TOKEN}"
```

새 thread를 만들어도 선호는 공유되지만 이전 대화의 “그것”이 자동으로 연결되지는 않는지 관찰한다. 선호를 삭제하면 기본 설명 길이·난이도로 돌아간다. 선호는 설명 방식만 바꿔야 한다. “초보자용”이라는 이유로 문서의 단위나 전망 여부를 생략해 사실을 바꾸면 안 된다.

## 50–60분: 실패를 분류하고 평가 결과를 읽기

[DB](../src/economy_flow_rag/database.py)의 `thread_lock`, `claim_request`, `recover_request`와 [HTTP 정책](../src/economy_flow_rag/api_http.py)의 오류 handler를 읽는다. 인증 사용자는 서버의 token 매핑으로 결정한다. `thread_id`를 아는 것은 접근 권한이 아니다. 다른 사용자의 토큰으로 같은 thread를 조회하면 404, 토큰 없이 조회하면 401이어야 한다.

같은 `request_id`와 payload를 다시 보내면 완료된 응답을 재사용한다. 같은 ID로 질문을 바꾸면 409다. 같은 thread의 동시 실행도 409다. 체크포인트와 요청 결과가 다른 transaction 경계이므로 프로세스가 중간에 죽으면 결과 미확정 상태가 남을 수 있다. 실패 후 새 ID를 무작정 발급하기 전에 상태를 확인한다.

```bash
uv run economy-flow-rag recover "$THREAD_ID" "$REQUEST_ID" --user alice
uv run pytest
uv run economy-flow-rag evaluate
```

복구 명령은 명시적인 운영 작업이다. 완료 checkpoint가 있으면 응답을 복구하고, 없으면 명시적 재시도를 위해 미확정 요청을 정리한다. 모델 호출 비용이나 외부 시스템 실행을 “정확히 한 번”으로 보장하는 기능은 아니다.

[평가셋](../data/evaluation-economy.json)을 읽는다. 기본 `evaluate`는 검색만 평가하며, 아래 명령만 실제 Gemini 생성 평가를 추가한다. 무료 호출 한도와 실행 시간을 확인하고 선택한다.

```bash
uv run economy-flow-rag evaluate --live
```

- Retrieval failure: 기대 문서·위치가 최종 후보에 없었다. `Recall@5`, `MRR`과 실제 후보를 확인한다.
- Generation failure: 올바른 문서가 있는데 답변의 숫자·단위·전망 여부를 잘못 설명했다. `answer_facts`와 원문을 판독한다.
- Source validation failure: 출처 ID·발췌·inline 인용이 맞지 않았다. 구조 검증이 한 번의 복구 생성 후 답변을 보류한다.
- Dependency failure: 모델 서버·Gemini quota·DB가 응답하지 않았다. 답변 품질 실패나 근거 부족으로 세지 않는다.

문서 주입 시나리오는 `injected_document_text`가 실제 검색 근거에 들어가야 한다. 질문에 공격 문구를 적는 것만으로 문서 주입 방어를 검증했다고 기록하지 않는다. 대체 응답으로 통과한 테스트와 실제 Gemini 관측도 구분한다.

마지막으로 자신에게 설명해 본다. “왜 기억을 벡터 DB에 전부 넣지 않았는가?”, “왜 리랭커가 생성 모델과 분리되는가?”, “왜 출처가 있어도 평가가 필요한가?” 이 세 질문에 실제 코드 흐름을 가리키며 답할 수 있으면 첫 학습 목표를 달성한 것이다.
