# 기술 설계

이 문서는 증권사 PDF를 대상으로 처음 만든 근거 기반 Q&A·검색의 기본 설계다. 이 경로는 legacy로 보존되며 같은 검색·생성·검증 구조를 다른 출처가 공유한다. 다중 출처 문서·시세·이슈·수집 확장은 [경제 확장 설계](economy-design.md)를 함께 본다.

## 책임과 데이터 흐름
PDF manifest → 안전한 다운로드 → 페이지 추출 → 페이지 내부 청크 → 로컬 임베딩 → reports/report_chunks.
질문 + thread checkpoint + 명시적 선호 → Gemini 독립 질의 해석 → PostgreSQL hybrid retrieval → 로컬 reranker → Gemini 구조화 답변 → 코드 출처 검증 → checkpoint + message request 결과.

FastAPI는 Docker에서 실행하고 llama-server 두 프로세스는 macOS에서 실행한다. Docker는 host.docker.internal로 접근하며 로컬 API 실행은 127.0.0.1을 사용한다. Python 의존성은 uv.lock, DB는 pgvector/pgvector:pg17 이미지로 관리한다. SQL migration은 CLI에서 명시적으로 실행하며 API 시작 시 DDL을 실행하지 않는다.

## 모델 경계
Inference.embed_documents(texts), embed_query(text), rerank(query, documents)는 HTTP로 로컬 서버를 호출한다. EmbeddingGemma 768차원, L2 정규화, 모델별 query/document prefix를 adapter에서 처리한다. Qwen3 reranker 지원을 실제 서버에서 검증한다. 모델 파일과 runtime 버전을 기록하고 QMD 데이터는 수정하지 않는다. Gemini는 google-genai SDK로만 호출한다. 무료 API quota는 프로젝트가 결정하며 application이 유료 대체 모델을 호출하지 않는다.

## 저장과 일관성
reports(id UUID, sha256, processing_version, title, company_code, publisher, published_at DATE, source_url, status)와 report_chunks(id UUID, report_id FK, page, content, search_text, search_vector, embedding vector(768)). 완료된 reports만 검색한다. 청크와 ready 상태는 같은 transaction에서 반영한다. 실패한 embedding은 기존 ready 버전을 변경하지 않는다.
threads(id UUID, user_id, created_at), preferences(user_id PK, length, level), message_requests(thread_id, request_id, payload_hash, status, response JSONB). 메시지 처리 중에는 전용 DB 연결의 session advisory lock으로 thread를 잠근다. 결과·checkpoint는 별도 commit 경계이므로 crash 후 outcome unknown을 완료 응답으로 꾸미지 않는다. 중복 pending은 409로 반환하고 명시적 recovery CLI가 해당 turn checkpoint를 확인한 뒤 정리한다.
LangGraph AsyncPostgresSaver의 checkpoint는 thread별 history와 마지막 완료 request 정보를 저장한다. 메시지는 제한된 최근 대화만 prompt에 포함한다. 선호는 사용자가 API로 명시한 값만 보존하며 PDF나 모델이 수정하지 않는다. 과거 메시지는 질문 해석용이고 사실 근거는 매 turn 새로 검색한다.

## API 코드 경계
api.py는 create_app의 공개 진입점과 앱 조립을 소유한다. api_runtime.py는 Runtime·lifespan·runtime 의존성, api_http.py는 앱별 인증과 공통 로그·오류 정책, api_routes.py는 endpoint 등록과 기존 요청 실행 순서를 소유한다. 자세한 경계와 보존 계약은 [API 리팩터링 설계](refactor-api.md)와 [ADR 0002](adr/0002-api-responsibilities.md)에 있다.

## HTTP 계약
POST /threads → id. GET/DELETE /threads/{id} → 소유권 확인 후 history 조회/삭제.
POST /threads/{id}/messages: request_id(UUID), question(1..2000), company_code(optional), published_from/to(optional ISO date). 같은 request_id/같은 payload는 완료 응답 재사용, 다른 payload 또는 처리 중은 409.
GET/PUT/DELETE /preferences: length(short/normal/detailed), level(beginner/standard).
답변: status(answered/insufficient_evidence), answer, citations[{chunk_id,report_id,publisher,published_at,page,source_url,quote}], request_id.
오류: {error:{code,message},request_id}. 401 인증, 404 타 사용자/없는 thread, 409 충돌, 422 입력, 503 의존성, 504 timeout.
공개 /health/live, /health/ready. ready는 DB와 로컬 추론 준비 상태만 검사하고 Gemini 유료/실제 호출을 하지 않는다.

## 운영 경계
환경의 token→user 매핑으로 두 사용자를 구성한다. 키·질문·PDF 본문은 로그에 기록하지 않는다. 모든 의존성 호출은 deadline과 최대 2회 일시 실패 재시도를 갖는다. 같은 질문을 무제한 재시도하거나 유료 fallback하지 않는다. 문서/청크/질문/후보/context/output 크기를 제한한다. 응답 형식과 원문 일치 검사는 의미적 진실성을 보장하지 않으므로 평가에 사람 판독 항목을 둔다.

## 검증 중 확정한 규칙
- Gemini에는 native response_json_schema를 전달한다. response_schema 변환 경로는 additionalProperties를 잘못 직렬화하는 실호출 오류가 있었다. Python에서 동일한 Pydantic 모델로 응답을 다시 검증한다.
- 출처 ID와 원문 발췌가 검증된 뒤 서버가 인용 마커를 렌더링한다. 모델의 마커 표시 누락은 사실 근거 오류와 구분한다. 정규화 후 4자 미만인 발췌는 거절한다.
- 미해결 요청이 남아 있는 대화는 다른 request ID도 거절한다. 최종 checkpoint와 요청 결과 저장 사이 실패가 발생하면 새 turn으로 checkpoint가 가려지기 전에 recovery를 수행한다.

- Gemini는 chunk_id와 quote_index만 선택하고 서버가 해당 문서의 원문 후보를 매핑한다. 긴 발췌 문자열을 enum으로 넣으면 Google의 schema state 제한에 걸리는 실호출 오류가 있어 숫자 인덱스를 사용한다. 문장 경계·행 기반 후보는 원문 공백 정규화 후 연속 부분 문자열이다. 서버가 원문 발췌와 인용 마커를 출력한다.
