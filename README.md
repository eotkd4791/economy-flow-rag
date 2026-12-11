# 경제 자료로 배우는 RAG와 Memory

공시(DART·EDGAR), 중앙은행·통계 자료(한국은행·Fed·ECOS·FRED), 증권사 공개 PDF를 근거로 답하고, 이슈 전후의 주가·지수 등락을 서버가 계산해 붙인다. 후속 질문과 사용자가 명시한 설명 선호를 기억한다. 먼저 실행을 준비하고 [60분 코드 학습](docs/learn-60-minutes.md)을 따라간다.

구현보다 추상적인 역할부터 파악하려면 [계약부터 읽는 순서](docs/code-reading.md)를 먼저 본다. 도메인 데이터 → 작은 Protocol → workflow → 모델·검색 구현 → 앱 조립 순서다.

```mermaid
flowchart LR
  PDF[공식 PDF] --> Parse[페이지·표 추출]
  Parse --> Embed[로컬 EmbeddingGemma]
  Embed --> PG[(PostgreSQL · pgvector)]
  Q[질문·대화 문맥] --> Resolve[Gemini 질의 해석]
  Resolve --> Search[키워드·벡터 검색 · RRF]
  PG --> Search
  Search --> Rank[로컬 Qwen3 Reranker]
  Rank --> Generate[Gemini 답변]
  Generate --> Validate[원문 인용 검증]
  Validate --> Answer[답변·페이지·출처]
  State[(PostgreSQL Checkpoint·선호)] <--> Q
```

## 비용과 범위

임베딩·리랭킹은 설치된 QMD의 GGUF 모델 파일을 재사용하며 외부 API를 호출하지 않는다. QMD의 코드·SQLite·인덱스·설정은 사용하거나 변경하지 않는다. 검색·대화·선호는 PostgreSQL에 저장한다. Gemini는 사용자가 발급한 무료 등급 프로젝트의 키로 호출한다. 무료 사용 가능 모델·한도는 계정에서 확인해야 하며 한도 초과를 유료 공급자로 우회하지 않는다. 이 앱이 Google 프로젝트의 결제 상태를 변경하지는 않는다.

웹 UI, 배포, 실시간 시세(일별만 저장), 자동 매매, OCR은 포함하지 않는다. PDF의 전망과 사실을 설명하는 범위다. 로컬에서 인증·멱등성·장애·복원·출처 검증을 시험하며 실제 배포의 백업·HTTPS·중앙 인증·분산 실행 제어는 별도 운영 설계가 필요하다.

## 1. 준비

필요한 도구: macOS, Docker, `uv`, Python 3.12, `llama-server`. Python은 `uv`가 준비할 수 있다. `llama-server`가 없으면 `brew install llama.cpp`로 설치한다. 이 환경에서 검증한 런타임과 파일 해시는 [로컬 모델 안내](docs/local-models.md)에 있다.

```bash
cd /Users/daesangyou/study/ai/stock-report-rag
uv sync --frozen --python 3.12
uv run stock-rag configure
```

`configure`는 `.env`에 Alice/Bob의 API 접근 토큰과 로컬 모델 서버 인증키를 생성한다. 이미 설정된 Gemini 키와 토큰은 덮어쓰지 않고 파일 권한을 600으로 설정한다. `.env`에 `GEMINI_API_KEY`를 직접 설정한다. 키를 채팅·로그·Git에 넣지 않는다. 변경 가능한 설정은 [.env.example](.env.example)을 참고한다. 모델 기본값은 `gemini-3.5-flash-lite`이며, 모델 사용 가능 여부는 발급한 프로젝트에 따라 달라질 수 있다.

## 2. 로컬에서 실행

```bash
scripts/local-models.sh start
scripts/local-models.sh probe
scripts/compose.sh up -d db
uv run stock-rag init
uv run stock-rag ingest
uv run uvicorn stock_rag.api:create_app --factory --host 127.0.0.1 --port 8000
```

`start`는 기존 관리 서버와 다른 인증키를 감지하면 중지 후 재시작하도록 안내한다. `configure` 전에 모델 서버를 실행했다면 `scripts/local-models.sh stop` 후 다시 시작한다. 기존 DB를 쓰던 경우에도 업그레이드 후 `init`을 다시 실행해야 새 검색이 동작한다. `init`은 SQL migration과 LangGraph checkpoint 테이블을 명시적으로 설치한다. API 시작 자체는 DDL을 실행하지 않는다. DB는 이 프로젝트 전용 Docker volume과 localhost:55432를 사용한다. `scripts/compose.sh`는 `docker compose`와 `docker-compose`를 모두 지원한다.

리포트 목록과 발행일·표 추출 기준은 [코퍼스 설명](docs/corpus.md), 원본 URL과 해시는 [manifest](data/reports.json)에 있다. 원본 PDF는 `data/pdfs/`에 내려받으며 Git과 Docker build context에서 제외된다. 중복 `ingest`는 이미 완료된 같은 해시·처리 버전의 벡터를 다시 만들지 않는다.

다른 터미널에서 CLI만으로도 같은 workflow를 실행할 수 있다. CLI의 `ask`는 로컬 ASGI 앱에 인증된 요청을 보내므로 별도의 API 서버가 없어도 동작한다.

```bash
uv run stock-rag ask '2026년 1월 30일 리포트의 삼성전자 영업이익 전망과 근거는?' \
  --company-code 005930 --published-from 2026-01-30 --published-to 2026-01-30
```

출력의 `thread_id`를 다음 `ask --thread-id ...`에 사용하면 프로세스를 종료한 뒤에도 대화가 이어진다. 기업·발행일 필터는 요청마다 명시한다. 날짜 필터는 리포트 발행일이며 실적 대상 연도와 다르다. `request_id`를 재사용하면 완료 응답을 다시 반환한다. 같은 ID에 다른 질문을 보내면 409다.

## 3. HTTP와 사용자 선호

아래 명령은 API 토큰을 화면에 출력하지 않고 현재 셸 변수에 넣는다. 이 토큰은 Gemini 키와 다르다.

```bash
export AUTH_TOKEN=$(uv run python -c 'from stock_rag.settings import Settings; print(next(k for k,v in Settings().auth_tokens.items() if v == "alice"))')
curl --fail-with-body -sS http://127.0.0.1:8000/health/ready
curl --fail-with-body -sS -X PUT http://127.0.0.1:8000/preferences \
  -H "Authorization: Bearer ${AUTH_TOKEN}" -H 'Content-Type: application/json' \
  -d '{"length":"short","level":"beginner"}'
```

선호는 사용자가 API로 명시한 값만 저장한다. “짧게 설명해줘”라는 대화 발화를 자동으로 영구 선호로 승격하지 않는다. 선호는 새로운 대화에도 반영되지만 리포트 근거를 대체하지 않는다.

| API | 동작 |
| --- | --- |
| `POST /threads` | 인증 사용자 소유 대화 생성 |
| `GET /threads/{id}` | 최근 대화 조회 |
| `DELETE /threads/{id}` | 대화·요청 결과·checkpoint 삭제 |
| `POST /threads/{id}/messages` | `request_id`, `question`, 선택적 `company_code`, `published_from`, `published_to`, `source_types`, `instrument`(`KRX:005930`, `US:AAPL`), `issue_id`. 이슈가 연결되면 `market_moves`가 추가된다 |
| `GET/PUT/DELETE /preferences` | 설명 길이·난이도 조회·변경·초기화 |
| `GET /health/live`, `/health/ready` | 프로세스 및 DB·로컬 모델 준비 상태 |

정확한 타입과 오류 형식은 [OpenAPI](docs/openapi.json)를 참고한다. `/docs`는 노출하지 않는다. `uv run stock-rag schema`로 명세를 갱신한다. 다른 사용자의 대화는 존재 여부를 공개하지 않고 404로 처리한다. `ready`는 Gemini를 호출하지 않으므로 무료 quota나 키 유효성까지 확인하지 않는다.

## 4. API도 Docker에서 실행

macOS 모델 서버를 Docker에서 접근하려면 인증키가 설정된 상태에서 재시작한다.

```bash
scripts/local-models.sh stop
scripts/local-models.sh start --host 0.0.0.0
scripts/local-models.sh probe
scripts/compose.sh --profile app up --build -d
```

이 모드는 모델 서버 포트를 호스트 네트워크에도 노출하므로 로컬 인증키가 필수다. API는 Docker의 `host.docker.internal`을 사용하고 사용자에게는 localhost:8000만 공개한다. 앞서 호스트에서 실행한 uvicorn이 있다면 포트 8000을 비운 뒤 시작한다. 모델 해시를 확인한 후 읽기 전용으로 로드하며 QMD 파일을 수정하지 않는다. Docker DB volume을 지우는 `down -v`는 학습 초기화에 필요하지 않다.

## 5. 경제 자료 수집

```bash
uv run stock-rag collect                       # 설정된 모든 출처를 한 번 수집
uv run stock-rag collect-link URL --metadata metadata.json
uv run stock-rag schedule --output ~/Library/LaunchAgents/dev.holali.stock-rag.collect.plist
```

**배포된 [data/sources.json](data/sources.json)은 모든 출처가 `terms: "unverified"`라서 그대로 실행하면 아무것도 수집하지 않고 skip한다.** 각 사이트의 이용약관·robots.txt를 직접 확인한 출처만 `"allowed"`로 바꾼다. API 키와 SEC 연락처는 `.env`의 `DART_API_KEY`, `ECOS_API_KEY`, `FRED_API_KEY`, `SEC_USER_AGENT`에 넣는다.

- ECOS `series`는 비어 있다. 통계표·항목 code와 기간별 실제 발표일(`releases`)을 확인해 넣어야 하며, 발표일이 없는 관측치는 저장하지 않는다.
- 한국은행 보고서의 `listing_url`·`link_pattern`은 확인 전 자리표시자다.
- FOMC 의사록(minutes)은 자동 수집하지 않는다. URL의 날짜는 회의일이고 공개는 약 3주 뒤라 발행일을 알 수 없다. 필요하면 `collect-link`에 `published_at`을 지정해 넣는다.
- `issues`에는 중앙은행·수동 문서의 이슈를 직접 등록한다: `issue_key`, `occurred_on`, `title`, `source_url`, `instruments`. DART·EDGAR 공시는 자동으로 이슈가 된다.
- 시세 라이브러리(pykrx·FinanceDataReader·yfinance)는 내부 요청을 이 앱의 정책 transport로 보낼 수 없다. `allowed`로 바꾸면 선언한 upstream의 robots와 호출 간격만 확인하므로, 라이브러리가 실제로 접속하는 곳까지 검토한 뒤 켠다.
- 요약의 출처별 상태는 success/failed/skip이다. 실패가 있으면 종료 코드 1, 설정 오류는 2다.
- 실제 공급자 호환 확인은 `uv run stock-rag collect --source SOURCE_ID --smoke --maximum 1`로 직접 실행한다(실제 네트워크 사용).

`collect-link`의 metadata 예: `{"terms_reviewed": true, "publisher": "작성자", "instruments": [], "published_at": "2026-02-03"}`. 링크 하나만 읽으며 robots.txt가 금지하면 수동 입력이어도 가져오지 않는다. x.com·Threads·토스증권·네이버 블로그·Seeking Alpha는 자동 설정에 넣으면 거부하고, 수동 입력도 해당 사이트의 robots.txt 때문에 skip될 수 있다.

`schedule`은 월~금 07:00 plist를 만들기만 한다. 시스템 시간대가 Asia/Seoul이 아니면 실패한다. 등록은 `launchctl bootstrap gui/$(id -u) <plist>`로 직접 한다. 실행 시각에 Docker DB와 로컬 모델 서버가 켜져 있어야 한다. 잠자기 중 지난 일정은 깨어날 때 실행되고, 전원이 꺼져 있으면 실행되지 않는다. 로그는 `data/collect.log`, `data/collect.error.log`다.

This product uses the FRED® API but is not endorsed or certified by the Federal Reserve Bank of St. Louis. 일부 FRED series에는 제3자 권리가 있다. 수집한 본문은 로컬 검색용이며 재배포하지 않는다.

## 6. 검사와 평가

```bash
TEST_DATABASE_URL=postgresql://stock_rag:local-rag-password@127.0.0.1:55432/stock_rag \
  scripts/check.sh
uv run stock-rag evaluate --output data/evaluation-results-retrieval.json
uv run stock-rag evaluate --fixture data/evaluation-economy.json --output data/evaluation-results-economy.json
uv run stock-rag evaluate --live --maximum 1 --output data/evaluation-results-live-smoke.json  # Gemini 실호출
```

`check.sh`는 Ruff lint·format·Pyright 타입 검사·pytest·패키지 빌드와 migration 포함 여부를 검사한다. DB 테스트는 무작위 schema에서 실행하고 끝에 그 schema만 제거한다. `TEST_DATABASE_URL`이 없거나 skip된 테스트가 있으면 실패한다. 테스트는 외부 네트워크를 차단하고 테스트 DB(loopback:55432)만 허용한다. 테스트의 대체 생성 응답은 실호출 품질 증거가 아니다.

기본 `evaluate`는 로컬 검색만 평가한다. `--live`만 Gemini 생성도 호출한다. 전체 live 평가에는 `--maximum`을 생략한다. 평가 JSON은 질문·기대 원문 페이지·확인할 사실·보류·문서 내 지시 공격 사례 19개를 포함한다. 지표는 관련 원문 페이지 기준 Recall@5·MRR이며, 발췌와 숫자·단위·전망 여부는 원본과 함께 사람이 판독한다. 자동 출처 검사 통과가 모든 문장의 사실적 정당성을 보증하지 않는다. 부분 실행 결과는 `complete:false`이며 서비스 오류를 근거 부족 답변으로 바꾸지 않는다.

## 7. 장애와 복구

한 대화에 동시에 두 요청이 들어오면 409다. 모델 quota·일시 장애는 최대 2회 재시도 후 503, timeout은 504다. 오류 응답의 `request_id`와 `X-Request-ID`를 로그와 연결한다. 로그는 단계별 시간·토큰 수·오류 종류를 기록하며 키·질문·PDF 본문은 기록하지 않는다.

모델 호출·checkpoint·요청 결과 저장은 하나의 분산 transaction이 아니다. 처리 중 서버가 중단되면 해당 요청을 미해결 상태로 보존하며 같은 대화의 새로운 요청도 막는다. 모델 호출이 끝났는지 모르는 상태를 완료로 꾸미거나 자동 중복 실행하지 않는다. 소유 사용자를 지정해 명시적으로 복구한다.

```bash
uv run stock-rag recover THREAD_ID REQUEST_ID --user alice
```

최종 checkpoint가 있으면 결과를 복구한다. 없으면 미해결 기록을 제거해 같은 요청을 명시적으로 다시 보낼 수 있게 한다. 이 경우 중단 전 Gemini가 처리한 토큰이 있었을 수 있으므로 추가 호출이 생길 수 있다. 대화 삭제는 관련 checkpoint와 요청 결과도 지운다. 서버를 중지하려면 uvicorn을 종료하거나 `scripts/compose.sh stop api db`, 모델은 `scripts/local-models.sh stop`을 사용한다.

## 읽을 문서

[60분 학습](docs/learn-60-minutes.md) · [명세·완료 기준](docs/spec.md) · [설계·API 계약](docs/design.md) · [모델 재사용 결정](docs/adr/0001-local-models-postgres.md) · [검증 결과](docs/verification.md) · [경제 확장 설계](docs/economy-design.md) · [다중 출처 결정](docs/adr/0004-multi-source-policy-market-data.md)
