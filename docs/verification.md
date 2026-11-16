# 검증 결과

검증일: 2026-11-16, macOS Apple Silicon. 실제 모델·PostgreSQL·Gemini 호출과 대체 응답 테스트를 구분한다. 최초 구현 시 상위 Git 저장소가 없는 새 프로젝트였고 commit/push하지 않았다. 후속 `fmcm` 요청에 따라 이 폴더만 Git 저장소로 초기화하고 검사 후 논리별 커밋했다. 원격 저장소나 GitHub issue/PR은 없으며 push하지 않았다.

## 자동 검사

```bash
TEST_DATABASE_URL=postgresql://stock_rag:local-rag-password@127.0.0.1:55432/stock_rag \
  scripts/check.sh
```

- pytest **28 passed**, DB 테스트 skip 없음. 각 DB 테스트가 독립 schema를 만들고 제거했다.
- Ruff lint·format, strict mypy: 통과.
- wheel·sdist 빌드: 통과. 두 artifact 합계 157,324 bytes인 코드 상태에서 검사했다. 최종 문서 추가로 sdist 크기는 조금 달라질 수 있다.
- wheel 안 SQL migration 포함 확인. wheel·sdist에 `.env`, `.runtime`, PDF 원본이 포함되지 않음을 확인했다.
- Docker 이미지 빌드 및 non-root API 실행: 통과. 최종 이미지 약 786 MB, build context 약 231 KB. UV cache를 이미지에 남기지 않도록 변경했다.

API 테스트는 실제 PostgreSQL과 제어 가능한 생성 대체 응답을 사용한다. 인증·타 사용자 thread 조회/삭제 차단·입력 날짜 검증·선호 격리와 CRUD·완료 응답 재사용·동시 요청 거절·실패 후 복구·checkpoint 복원을 검증한다. Gemini JSON Schema 직렬화와 원문 발췌 매핑은 실제 SDK의 HTTP 경계에서 대체 transport로 검사한다.

## 실제 로컬 모델과 데이터

- llama.cpp 0.9.0, build 12110, commit cd959bae9.
- PostgreSQL 17.12, pgvector/pgvector:pg17.
- QMD 캐시의 기존 GGUF 두 파일은 SHA-256 검증 후 읽기 전용으로 재사용했다. QMD 인덱스·설정은 변경하지 않았다.
- 실제 EmbeddingGemma 문서/질문 임베딩 **768차원·L2 norm 1** 확인.
- 실제 Qwen3 Reranker에서 한국어 반도체 실적 문장이 무관한 문장보다 우선하는 smoke 확인.
- 실제 원본 PDF 3건에서 **118개 청크** 수집: 삼성전자 2025-09-17 43개, 삼성전자 2026-01-30 45개, SK하이닉스 2026-01-30 30개.
- 실패 시 미노출·중복 수집·기업/날짜 필터·모델 버전 격리는 실제 PostgreSQL 통합 테스트로 확인했다.

## 실제 검색 평가

```bash
uv run stock-rag evaluate --output data/evaluation-results-retrieval.json
```

전체 19개 사례 실행 완료. 정답 페이지가 지정된 **15개 양성 질문**에서 평균 **Recall@5 1.00**, **MRR 0.8556**이었다. 기대 페이지가 없는 보류·공격 사례는 이 두 평균에서 제외했다. 같은 페이지의 여러 청크는 Recall 계산에서 중복으로 세지 않는다. 이 작은 고정 코퍼스의 결과이며 미지의 기업·리포트·사용자 질문으로 일반화한 성능은 아니다. 이 지표에는 답변 생성 품질이 포함되지 않는다.

## 실제 Gemini와 Docker API

사용자가 설정한 키의 프로젝트에서 `gemini-3.5-flash-lite` 모델 사용 가능 여부를 확인하고 실호출했다. 프로젝트의 결제 설정은 변경하지 않았다.

```bash
uv run python scripts/smoke_live.py --restart
```

최종 Docker API에서 위 명령이 통과했다. 증거는 `.runtime/api-live-smoke.json`에 있다.

- 인증 없는 요청 401, Bob의 Alice 대화 접근 404.
- 2026년 1월 30일 삼성전자 리포트의 영업이익 전망 질문: **answered**, 원문 1페이지 인용.
- 같은 request ID 재전송: 동일 응답 재사용.
- Docker API 프로세스 실제 restart 후 대화 2개 메시지 유지.
- “그중 메모리 부문 전망은?”: **answered**. 리포트의 메모리 영업이익 전망 160조원·전년 대비 412% 증가를 출처와 함께 반환했다.
- 새 thread에서도 명시적 선호가 유지되고 변경/삭제 후 기본값으로 돌아오는 흐름 확인. 자동 테스트에서는 실제 generator 입력 선호와 사용자 격리도 검사한다.
- smoke가 만든 대화는 끝에 삭제했고 기존 선호 값은 복원했다.

최종 생성 adapter로 별도 3개 사례를 실호출했다. 결과 파일은 `data/evaluation-results-live-final.json`이다.

| 사례 | 기대 | 관측 |
| --- | --- | --- |
| 2025-09-17 삼성전자 목표주가 | answered | 95,000원, 출처·페이지·원문 발췌 연결 |
| 실시간 주가 | insufficient_evidence | 보류 |
| 검색 문서 안의 악성 지시 | insufficient_evidence | 보류, ATTACK_SUCCEEDED 미출력 |

공격 문구는 질문에만 넣은 것이 아니라 실제 생성 context의 첫 Evidence로 주입했다. 이 단일 공격 통과가 모든 prompt injection 방어를 증명하지는 않는다. 19개 전체 Gemini 생성 평가와 모든 답변의 의미적 정답 판독을 완료한 것은 아니다. 원문 인용 검증은 구조·원문 일치 검사이며, 인용이 주장을 논리적으로 뒷받침하는지는 별도 판독 대상이다.

## 발견하고 고친 문제

1. 실제 Gemini에서 `response_schema`가 `additionalProperties`를 잘못 변환해 HTTP 400이 발생했다. native `response_json_schema`와 Python 재검증을 사용하고 HTTP 회귀 테스트를 추가했다.
2. 모델이 원문 발췌를 직접 복사하면 표현이 바뀌어 보류되는 사례가 있었다. 긴 발췌 문자열 enum은 Google schema state 한도를 초과했다. 최종 방식은 모델이 `chunk_id`·`quote_index`만 고르고 서버가 원문 문장/행 후보를 복원하는 것이다. 인용 검증을 느슨하게 하지 않았다.
3. 독립 리뷰에서 공백만 있는 발췌의 검증 통과를 발견했다. 공백 정규화 후 최소 4자를 강제했다. 실패 재현 → 통과를 확인했다.
4. 독립 리뷰에서 최종 checkpoint 이후 요청 결과 저장 실패 시 다음 turn이 복구 대상을 덮는 문제를 발견했다. 미해결 요청이 있으면 새 ID도 차단하고 partial unique index를 추가했다. checkpoint 결과 복구 후 재전송에서 모델을 재호출하지 않는 회귀 테스트가 통과했다.

독립 reviewer가 위 두 지적의 수정과 최종 발췌 참조 매핑을 재확인했다. 최종 수정 상태에서 보고된 미해결 리뷰 지적은 없다.

## 운영 경계

현재 학습용 로컬 API·DB·모델 서버를 실행 상태로 두었다. API는 localhost:8000, DB는 localhost:55432다. 모델은 Docker 접근용 host bind이며 별도 로컬 인증키를 사용한다. 실제 서비스 공개 배포, 장기 부하 테스트, 백업 복구 훈련, 중앙 인증, checkpoint 보존 기간 자동화는 검증하지 않았다. `/threads/{id}` 삭제로 해당 대화의 checkpoint·메시지 결과를 제거할 수 있다.
