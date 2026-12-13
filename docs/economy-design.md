# 경제 RAG 확장 기술 설계

상태: 2026-12-11 구현됨. `design.md`는 PDF Q&A의 기본 설계이며 아래가 확장 동작의 설계다.

## 현재 코드 근거와 확장 위치

| 기존 근거 | 보존·확장 방식 |
| --- | --- |
| `src/economy_flow_rag/interfaces.py:8` | Generator/DocumentEmbedder/SearchInference 유지, 수집 SourceAdapter·PolicyTransport·MarketProvider는 소비자별 Protocol 추가. |
| `src/economy_flow_rag/ingestion.py:23`, `:188` | 하나증권 allowlist·캐시·PDF 추출·atomic publish 보존. 신규 문서 수집은 별도 document_ingestion.py, 기존 경로는 bridge로 통합. |
| `src/economy_flow_rag/retrieval.py:53` | legacy reports와 새 ready document index를 합쳐 필터 후 RRF/rerank; 이전 처리 fingerprint 호환을 보존. |
| `src/economy_flow_rag/api.py:10`, `api_runtime.py:31` | create_app(generator=..., inference=..., retriever=...) 유지. optional keyword-only market context 의존성 추가 가능, 기존 positional 인자 유지. |
| `src/economy_flow_rag/database.py:23`, `:106` | migrate() 파일 순서·advisory lock 유지. request hash는 새 기본 필드 때문에 과거 retry가 깨지지 않도록 호환 hash를 검증. |
| `src/economy_flow_rag/workflow_state.py:82`, `workflow.py:31` | 기존 직렬화·복원 보존, 새 optional 필드는 없는 checkpoint에서도 기본값. |
| `src/economy_flow_rag/answer_validation.py:19` | chunk/quote 검증 유지, PDF 아닌 위치와 검증된 숫자 문단 추가. |
| `tests/test_ingestion.py:120` | 현재 테스트가 001 SQL만 직접 읽는다. fixture 정리 커밋에서 migrate()로 바꾸되 기존 assertions 유지. |
| `scripts/check.sh:4`, `pyproject.toml:48` | uv sync --frozen·Ruff·Pyright·pytest·build 유지, skip 검출·신규 migration 패키징 검사 추가. |

## 데이터 흐름과 경계

설정된 discovery → 정책 HTTP → adapter.parse(bytes, metadata) → DocumentInput/Observation/Bar → 로컬 저장 → 문서 embedding index 발행 → 기존 retrieval → 기존 workflow + 서버 계산 market context → 검증된 답변이다.

SourceAdapter는 discover(window)와 parse(payload, metadata)를 분리하며 parser는 I/O 없이 fixture를 받는다. transport는 요청·robots·redirect·rate limiting을 단일 경계에서 담당한다. collection.py가 adapter registry, 실행 lock, 진행 상태와 요약을 소유한다. 시세 provider는 라이브러리를 감싸며 parser/정규화와 실제 다운로드를 분리한다. 임의 library 내부 요청을 정책 경계 밖에 두지 않는다.

본문 저장과 embedding 완료는 분리한다. 수집된 버전은 남기되 index 전체가 성공한 transaction에서만 ready가 된다. 새 버전 index 실패 시 이전 ready 버전이 계속 검색된다. API 구성은 수집을 실행하지 않는다.

## 추가 migration 설계

001–003 SQL은 수정하지 않는다. 다음 파일만 추가하고 `migrate()`로 빈 DB·기존 DB·재실행을 검증한다. 모든 FK에 index를 두며 삭제 cascade는 소유 관계에만 사용한다. 문서/이슈를 삭제해 과거 인용을 무효화하는 정리 작업은 이번에 없다.

### 004_documents.sql

- `documents(id uuid PK, source_url text UNIQUE NOT NULL)`: 원본 URL은 비밀정보 제거한 HTTPS, fragment 제거·host 소문자화만 한다. 의미 있는 query는 유지한다.
- `document_versions(id uuid PK, document_id FK, version_no int>0, source_type text CHECK enum, provider text, language text CHECK ko/en, title text, publisher text, published_at date, collected_at timestamptz, content_sha256 char(64), raw_sha256 char(64), parser_version text, body text)`: 모두 NOT NULL·비어 있지 않은 본문/title/publisher·hex hash CHECK. UNIQUE(document_id, content_sha256), UNIQUE(document_id, version_no). document row lock 아래 version_no 할당, 동시 insert 충돌은 기존 버전 반환. raw_sha256는 원 응답 bytes hash다.
- `instruments(id uuid PK, market text CHECK KRX/US, symbol text, name text, UNIQUE(market,symbol))`: KRX 6자리 CHECK, US ticker는 대문자·숫자·점·하이픈 허용. provider ticker와 도메인 symbol은 별도 mapping 설정으로 관리한다.
- `document_instruments(version_id FK, instrument_id FK, PRIMARY KEY(...))`: instruments=[] 허용, 입력 필드 존재 검증은 Pydantic에서 수행한다.
- `document_indexes(id uuid PK, version_id FK, processing_version text, status text CHECK ready, UNIQUE(version_id,processing_version))`.
- `document_chunks(id uuid PK, index_id FK, ordinal int>=0, page int NULL, locator text NOT NULL, content text 길이 1..1800, search_text text, search_vector generated tsvector simple, embedding vector(768), UNIQUE(index_id,ordinal))`: PDF page>0, HTML/XML은 page NULL·section/paragraph locator. GIN search_vector, index/version 발행일·source_type lookup index 추가.
- `legacy_document_links(report_id uuid PK FK reports, version_id FK document_versions)`: 캐시 PDF로 신규 수집 모델을 채우는 명시적 bridge가 연결한다. 과거 raw PDF sha256를 content_sha256로 거짓 복사하지 않는다. cache 없으면 원본을 정책 경유로 얻거나 bridge skip한다. 기존 reports/chunks는 삭제하지 않는다.

### 005_market_data.sql

- `market_bars(id uuid PK, instrument_key text, provider text, session_date date, price_basis text CHECK raw, open/high/low/close numeric, volume numeric, currency text, source_url text, collected_at timestamptz, content_sha256 char(64), corporate_action bool, UNIQUE(instrument_key,provider,session_date,price_basis,content_sha256))`. OHLC 양수·high>=open/close/low·low<=open/close·volume>=0 검사. 지수 volume은 NULL 허용, 가격 결측 bar는 저장하지 않고 수집 결과에 사유를 남긴다. instrument_key는 종목 외 INDEX:KOSPI/INDEX:SP500도 허용한다.
- `market_sessions(market text, session_date date, PRIMARY KEY(...))`: provider의 benchmark 거래일로 캘린더를 구성한다. 불완전 구간은 완료된 캘린더로 간주하지 않으며 수익률 unavailable. `market_coverage(provider, market, start_date, end_date, collected_at)`로 성공한 범위를 표시한다.
- `macro_series(id uuid PK, provider text, series_key text, title text, unit text, frequency text, source_url text, UNIQUE(provider,series_key))`.
- `macro_observations(id uuid PK, series_id FK, period_start date, period_end date, released_at date NOT NULL, value numeric NULL, missing_reason text NULL, vintage_key text, collected_at timestamptz, source_url text, content_sha256 char(64), UNIQUE(series_id,period_start,period_end,vintage_key,content_sha256))`. value와 missing_reason 중 하나만 존재; 수정치 append, 동일 응답 no-op. 조회는 지정 시점 또는 최신 vintage 선택, 발표일 없이 삽입 금지.
- 시세 수정도 append하여 계산 근거 bar ID를 재현한다. 조회는 provider·가격 기준을 고정하고 가장 최근 수집 revision 선택. 거래일 중복은 하나만 사용한다. macro를 검색 문서로 만들 때 series/기간/vintage 기반 공개 URL+정규화 본문을 만들고 원 API key는 포함하지 않는다.

### 006_issues.sql

- `issues(id uuid PK, issue_key text UNIQUE, occurred_on date, title text, origin text CHECK disclosure/config/manual)`.
- `issue_documents(issue_id FK, version_id FK, PRIMARY KEY(...))`, `issue_instruments(issue_id FK, instrument_id FK, PRIMARY KEY(...))`.
- 공시 issue_key는 provider+공시 접수/accession ID, 그 외는 검토된 manifest ID다. 문서 내용 수정은 같은 issue에 버전 추가다. 다른 날짜/사건은 별도 issue다.
- 수익률은 저장 bar ID와 계산 버전을 포함해 요청 시 계산한다. materialized return 테이블은 만들지 않는다. 완료 응답 JSON/checkpoint가 사용한 숫자·bar IDs를 고정하므로 retry 시 수정 시세로 다시 계산하지 않는다.

### 007_collection_runs.sql

- `collection_runs(id uuid PK, started_at, ended_at, status)`와 `collection_source_results(run_id FK, source_id, status CHECK success/failed/skip, reason, created_count, unchanged_count, skipped_count, failed_count, PRIMARY KEY(run_id,source_id))`.
- `collection_cursors(source_id PK, last_success_at, cursor jsonb)`: `--from`·`--to`·smoke가 없는 실행만 cursor를 실행 기준일로 갱신한다. 출처 실패 시에는 전진시키지 않되, 읽을 수 없는 문서만 거부한 실행은 `failed`·failed_count로 기록하고 전진한다(거부 URL은 log에 남으며 다시 받으려면 `--from`). overlap window 재수집은 멱등 저장으로 처리한다. 전역 session advisory lock으로 중복 collect를 차단한다.

### 008_current_version.sql

`document_versions.current_seq`는 URL이 마지막으로 제공한 버전을 나타낸다. 본문이 A→B→A로 돌아오면 새 행 없이 A의 current_seq만 올린다. 검색과 설정 이슈 연결은 version_no가 아니라 current_seq가 가장 큰 ready 버전을 고른다.

### 시세 가격 기준

yfinance의 OHLC·Volume은 `auto_adjust=False`여도 분할 조정값이다. 오늘까지의 `Stock Splits`를 함께 받아 각 거래일 이후의 분할 비율을 곱해(거래량은 나눠) 비수정 가격으로 저장한다(소수 4자리). 벤치마크의 가격 결측일도 거래일로 남겨 해당 구간을 `missing_benchmark`로 보고한다.

### 수동 링크 접속

한 번 해석해 public으로 확인한 IP에만 접속하고 Host header와 TLS SNI·인증서 검증에는 원래 이름을 쓴다. HTTPS proxy 환경에서는 인증서 검증이 실패해 수동 링크를 가져오지 못한다.

## 기존 저장·HTTP 호환성

legacy ingest 호출 signature와 결과 status를 보존한다. 신규 bridge 이후 검색에서는 legacy_document_links가 있고 현재 검색 fingerprint의 ready 대체 index가 존재하는 경우에만 report 중복을 제거하고 새 version을 사용한다. bridge만 있고 embedding이 실패했거나 fingerprint가 다르면 legacy 검색을 유지한다. bridge 전에는 reports도 조회한다. PDF citation은 legacy report/chunk ID를 유지하도록 bridge mapping을 제공하거나 legacy 근거 경로를 유지한다. 과거 저장 응답은 그대로 재생한다.

신규 Evidence는 document_version_id/source_type/language/locator/instruments를 optional default로 확장하고 company_code는 nullable로 확장한다. report_id는 신규 문서에서는 version UUID의 호환 별칭, page는 비PDF에서 null, locator는 실제 위치다. 기존 PDF의 page int·ID 값은 바뀌지 않는다. Answer.market_moves는 내부 기본 빈 목록이며 이슈 없는 기존 응답에는 필드를 생략한다. FastAPI response_model_exclude_unset과 serializer의 조건부 필드 추가로 기존 key 집합을 보존한다. 기존 응답이 정확히 재생되어야 하는 경로는 새 기본 필드를 강제로 주입하지 않는다. OpenAPI와 legacy checkpoint fixture를 함께 검증한다.

request hash: 새 필터가 전부 기본값이면 기존 5개 필드 직렬화 순서와 null 포함 방식을 그대로 hash한다. 새 필터가 있으면 versioned canonical payload를 hash한다. 기존 완료/pending request의 같은 입력 retry가 409로 바뀌지 않아야 한다. 새 필터 변경은 409다. 회복·thread lock 순서는 바꾸지 않는다.

## 수집·스케줄 실행

`data/sources.json`에 source_id, provider, allowed_hosts, discovery URL/series/corp/CIK 목록, 최소 간격, policy 검토 링크·시각·허용 범위, lookback, instrument mapping을 둔다. API 키는 Settings의 SecretStr 환경변수 DART_API_KEY/ECOS_API_KEY/FRED_API_KEY, SEC_USER_AGENT에는 실제 연락처를 사용한다. 키나 연락처를 fixture로 복사하지 않는다.

`economy-flow-rag collect --config data/sources.json`은 모든 자동 adapter와 시세 adapter를 실행한다. 기본 window는 마지막 성공일−7일에서 현재까지, 초기 30일이며 장기 20거래일 계산에 부족하면 unavailable로 표시한다. 조회 범위 override --from/--to를 지원한다. 한 출처 실패 후 다음 출처를 실행하고 summary JSON을 출력한다. 실패가 있으면 종료 1, 설정 오류 2, 전부 success/skip이면 0이다. missing_key/policy_unverified/robots_denied/no_new_data 사유를 구별한다. 등록한 차단 도메인은 실행 전 2로 거부한다.

수동 경로는 `economy-flow-rag collect-link URL --metadata PATH`로 확정한다. URL 하나의 본문만 처리하며 자동 registry에 추가하지 않는다. `economy-flow-rag schedule --output PATH`는 plist를 생성만 한다. Label=dev.holali.economy-flow-rag.collect, 절대 ProgramArguments(.venv/bin/economy-flow-rag, collect, --config, 절대 경로), WorkingDirectory·로그 경로, StartCalendarInterval 5개(Weekday 1..5, Hour 7, Minute 0), RunAtLoad=false·KeepAlive=false. launchd 달력은 시스템 시간대를 따르므로 생성 시 macOS 시간대가 Asia/Seoul인지 검증하고 다르면 명시적으로 실패한다. TZ 환경변수만으로 스케줄 시간대를 보장한다고 쓰지 않는다. sleep 중 실행 지연과 전원 꺼짐 중 미실행 가능성을 README에 설명한다. 실제 launchctl 등록은 이번 구현 검증에 필요 없다.

## 추가 의존성

`pyproject.toml`과 `uv.lock` 변경은 구현 commit에서만 한다. 신규 직접 의존성은 `beautifulsoup4`(HTML 본문과 DART 원문. 실제 DART 원문은 well-formed XML이 아니라서 관대한 `html.parser`로 읽고 DTD entity를 확장하지 않는다), `finance-datareader`(import FinanceDataReader), `pykrx`, `yfinance`, `pandas`(세 시세 adapter 표준화에서 직접 사용)다. 기존 httpx/pdfplumber/pypdf/psycopg/kiwipiepy는 재사용한다. robots·plist·timezone·hash는 표준 라이브러리를 우선한다. Python 3.12에서 resolve한 실제 버전과 다음 breaking release 미만 범위를 기록하고 uv.lock을 커밋한다. 호환 버전 조합은 아직 unverified이며 임의 버전을 문서에서 확정하지 않는다. typed wrapper와 필요한 최소 third-party stub을 사용하고 프로젝트 자체 stub 생성·검사 완화는 하지 않는다.

시세 라이브러리의 native curl 전송을 Python socket monkeypatch만으로 차단할 수 있다고 가정하지 않는다. 테스트에서는 download 경계를 fake로 강제하고 httpx/requests/curl_cffi 실제 send도 차단한다. FinanceDataReader·pykrx는 session 주입이 불가능해 라이브러리 내부 요청 하나하나를 정책 transport로 통제할 수 없다. 항상 skip하면 D5·D9의 시세 자동 수집이 불가능하므로, 배포 설정은 `terms=unverified`(policy_unverified skip)로 두고 사용자가 라이브러리 내부 요청까지 검토해 `allowed`로 바꾼 provider만 실행한다. 실행할 때도 선언한 upstream URL의 robots와 도메인 간격을 종목 호출마다 확인한다. 라이브러리 내부의 개별 요청은 검사되지 않는다는 한계를 README에 남긴다. 2026-12-13부터 한국 시세는 transport를 거치는 금융위원회 API(`fetch_data_go_kr`)로 받고, yfinance만 `robots: "ignore"` 예외로 라이브러리 gate를 통과한다(ADR 0004).

스케줄 근거: [Apple timed jobs](https://developer.apple.com/library/archive/documentation/MacOSX/Conceptual/BPSystemStartup/Chapters/ScheduledJobs.html), [Apple launchd.plist](https://github.com/apple-oss-distributions/launchd/blob/main/man/launchd.plist.5). Weekday 0/7은 일요일이며 sleep 중 지난 일정은 wake 때 합쳐 실행된다. timezone 정책은 이 프로젝트가 Asia/Seoul host를 전제로 제한하는 결정이다.
