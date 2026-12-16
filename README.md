# economy-flow-rag

[![check](https://github.com/eotkd4791/economy-flow-rag/actions/workflows/check.yml/badge.svg)](https://github.com/eotkd4791/economy-flow-rag/actions/workflows/check.yml)

한·미 경제 흐름을 묻고 답하는 RAG다. DART·EDGAR 공시, ECOS·FRED 통계, 한국은행·Fed 결정문, 사용자가 넣은 링크를 근거로 답한다. 답변에는 실제 검색 원문에 있는지 검증한 인용이 붙는다. 이슈 전후의 주가·지수 등락은 모델이 아니라 서버가 저장된 시세로 계산해 붙인다. 후속 질문과 사용자가 명시한 설명 선호를 기억한다.

![웹 대화 화면 데모: 토큰 로그인, FOMC 질문, 삼성전자 잠정실적 질문과 이슈 전후 등락 표, 투자 조언 거절](docs/demo/demo.gif)

공부용 로컬 프로젝트다. 실행을 준비한 뒤 [60분 코드 학습](docs/learn-60-minutes.md)을 따라가거나, 추상적인 역할부터 보려면 [계약부터 읽는 순서](docs/code-reading.md)를 읽는다.

## 무엇을 하고 무엇을 하지 않나

| 한다 | 하지 않는다 |
| --- | --- |
| 공시·통계·중앙은행 자료·수동 링크 수집과 버전 관리 | 언론사 뉴스 수집 (아직 없음. 정부 보도자료·Guardian API가 후보) |
| 키워드+벡터 하이브리드 검색, 로컬 리랭킹, 원문 인용 검증 | 클라우드 배포 (웹 화면은 로컬 전용) |
| 이슈 뒤 1·5·20거래일 수익률과 지수 대비 초과수익률 계산 | 실시간 시세(일별만 저장), 자동 매매, 투자 조언 |
| 대화 이력과 사용자 설명 선호 기억 | OCR, 로그인·유료벽 우회 |

x.com·Threads·토스증권·네이버 블로그·Seeking Alpha처럼 자동 수집을 막는 곳은 자동 설정에서 거부한다. 수동 입력도 해당 사이트의 robots.txt를 지킨다.

## 구조

두 흐름이 서로 다른 시점에 돈다. 평일 아침에는 자료를 모아 색인하고, 질문이 오면 그 색인으로 답한다.

### 수집과 색인

![경제 자료 수집과 색인](docs/diagrams/collection.svg)

- 외부로 나가는 모든 HTTP 요청은 [정책 transport](src/economy_flow_rag/policy_transport.py) 한 곳을 지난다. 허용 호스트, robots.txt, 도메인별 요청 간격, 응답 크기, 사설 IP 차단(SSRF)을 여기서 검사한다.
- [출처 어댑터](src/economy_flow_rag/sources/)가 응답을 문서 또는 통계 관측치로 파싱한다. 문서는 URL과 본문 해시로 버전을 만든다. 같은 본문이면 새 행을 만들지 않고, 본문이 바뀌면 새 버전을 남긴다.
- [색인 발행](src/economy_flow_rag/document_ingestion.py)은 문서를 약 800자(100자 겹침) 청크로 나누고, 로컬 EmbeddingGemma로 768차원 벡터를 만들고, Kiwi 형태소로 키워드 색인을 만든다. 모든 청크가 성공해야 색인이 검색에 노출된다. 처리 버전에 임베딩 모델 fingerprint가 들어 있어서 모델을 바꾸면 다시 색인한다.
- 일별 시세는 한국은 금융위원회 공식 API(정책 transport 경유), 미국은 yfinance로 받는다. yfinance의 내부 요청은 정책 transport로 보낼 수 없고, Yahoo robots.txt 금지를 ADR 0004에 기록한 예외로 둔다. 호출 간격은 계속 지킨다.

### 질문 처리

![질문 하나가 답이 되기까지](docs/diagrams/question-flow.svg)

- [workflow](src/economy_flow_rag/workflow.py)는 LangGraph의 네 단계(resolve → retrieve → generate → validate)다. 상태는 PostgreSQL checkpoint에 저장되어 프로세스를 다시 띄워도 대화가 이어진다.
- **질의 해석**: 대화 이력이 있을 때만 Gemini가 질문을 독립 검색 질의로 바꾼다. 검색 자체는 Gemini가 아니라 서버 코드가 한다.
- **하이브리드 검색**([retrieval.py](src/economy_flow_rag/retrieval.py)): 키워드 검색과 pgvector 코사인 검색을 각각 돌리고 RRF로 합쳐 상위 20개를 고른다. 로컬 Qwen3 리랭커가 이 중 5개를 남긴다. (질문, 후보) 쌍의 리랭크 점수는 프로세스 메모리에 캐시해 같은 질문을 다시 검색할 때 리랭커를 다시 부르지 않는다([ADR 0009](docs/adr/0009-rerank-score-cache.md)).
- **답변 생성**([generation.py](src/economy_flow_rag/generation.py)): 모델은 인용 문장을 직접 쓰지 않고 `chunk_id`와 `quote_index`만 고른다. 서버가 번호를 원문 문장으로 바꾼다. 모델 호출만 [gemini.py](src/economy_flow_rag/gemini.py) 어댑터가 맡으므로 모델을 바꿔도 이 로직은 그대로다.
- **인용 검증**([answer_validation.py](src/economy_flow_rag/answer_validation.py)): 인용이 실제 검색 원문에 있는지 확인한다. 실패하면 한 번 다시 생성하고, 또 실패하면 근거 부족으로 기권한다. 검증 통과는 출처 구조가 맞다는 뜻이고, 주장의 의미적 정답을 보증하지는 않는다.
- **시세 등락**([market_context.py](src/economy_flow_rag/market_context.py)): 인용된 문서에 연결된 이슈가 있으면 저장된 시세로 1·5·20거래일 등락을 계산해 붙인다. 등락은 인과관계를 뜻하지 않는다고 함께 적는다.

그림의 원본은 [docs/diagrams/](docs/diagrams/)의 HTML이다.

## 비용

임베딩·리랭킹은 설치된 QMD의 GGUF 모델 파일을 읽기 전용으로 재사용하며 외부 API를 호출하지 않는다. QMD의 코드·SQLite·인덱스·설정은 사용하거나 변경하지 않는다. 검색·대화·선호는 PostgreSQL에 저장한다. Gemini는 사용자가 발급한 무료 등급 프로젝트의 키로 호출한다. 무료 한도는 계정에서 확인해야 하며, 한도 초과를 유료 공급자로 우회하지 않는다. 이 앱은 Google 프로젝트의 결제 상태를 바꾸지 않는다.

로컬에서 인증·멱등성·장애·복원·출처 검증을 시험한다. 실제 배포에 필요한 백업·HTTPS·중앙 인증·분산 실행 제어는 별도 운영 설계가 필요하다.

## 1. 준비

필요한 도구: macOS, Docker, `uv`, Python 3.12, `llama-server`. Python은 `uv`가 준비할 수 있다. `llama-server`가 없으면 `brew install llama.cpp`로 설치한다. 이 환경에서 검증한 런타임과 파일 해시는 [로컬 모델 안내](docs/local-models.md)에 있다.

```bash
uv sync --frozen --python 3.12
uv run economy-flow-rag configure
```

`configure`는 `.env`에 Alice/Bob의 API 접근 토큰과 로컬 모델 서버 인증키를 만든다. 이미 설정된 Gemini 키와 토큰은 덮어쓰지 않고 파일 권한을 600으로 설정한다. `.env`에 `GEMINI_API_KEY`를 직접 넣는다. 키를 채팅·로그·Git에 넣지 않는다. 바꿀 수 있는 설정은 [.env.example](.env.example)에 있다. 모델 기본값은 `gemini-3.5-flash-lite`이며, 사용 가능 여부는 발급한 프로젝트에 따라 다르다. 생성 공급자는 `GENERATION_PROVIDER`로 고르며 `gemini`(기본값)와 `anthropic`을 쓸 수 있다. `anthropic`은 모델 `ANTHROPIC_MODEL`(기본 `claude-haiku-5-5`)과 추론 강도 `ANTHROPIC_EFFORT`(기본 `low`)를 받고, 키는 `.env`가 아니라 SDK가 찾는 `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` 또는 `ant auth login` 프로필을 쓴다([ADR 0008](docs/adr/0008-anthropic-generation-provider.md)). 새 공급자는 어댑터 파일과 설정을 추가하고 `generation_factory.py`의 공급자 분기에 넣는다([ADR 0007](docs/adr/0007-generation-provider-seam.md)).

## 2. 로컬에서 실행

```bash
scripts/local-models.sh start
scripts/local-models.sh probe
scripts/compose.sh up -d db
uv run economy-flow-rag init
uv run uvicorn economy_flow_rag.api:create_app --factory --host 127.0.0.1 --port 8000
```

`start`는 기존 관리 서버와 다른 인증키를 감지하면 중지 후 재시작하도록 안내한다. `configure` 전에 모델 서버를 실행했다면 `scripts/local-models.sh stop` 후 다시 시작한다. `init`은 SQL migration과 LangGraph checkpoint 테이블을 설치한다. API 시작 자체는 DDL을 실행하지 않으므로, 코드를 업데이트한 뒤에도 `init`을 다시 실행한다. 빠뜨리면 새 열이 없어 질문이 503(`DATABASE_UNAVAILABLE`)으로 실패한다. 문서 제목을 임베딩·재순위에 넣도록 바뀐 이번 업데이트 뒤에는 로컬 모델 서버를 켠 상태에서 `uv run economy-flow-rag reindex`를 한 번 실행해야 한다. 빠뜨리면 새 처리 버전(`doc-section-800-overlap100-kiwi-v2-title`) 인덱스가 없어 검색 결과가 비어 있다. 이미 인덱스가 있는 문서만 다시 임베딩하며 이전 인덱스는 지우지 않고, 다시 실행해도 새로 만드는 것이 없다. DB는 이 프로젝트 전용 Docker volume과 localhost:55432를 쓴다. `scripts/compose.sh`는 `docker compose`와 `docker-compose`를 모두 지원한다.

질문하려면 먼저 5절의 `collect`로 문서를 한 번 수집한다.

브라우저에서 `http://127.0.0.1:8000/`을 열면 대화 화면이 나온다. `.env`의 `AUTH_TOKENS`에 있는 토큰을 한 번 입력하면 서버가 `HttpOnly; SameSite=Strict` 세션 쿠키를 발급하고, 화면의 JS는 토큰을 저장하지 않는다. 대화 ID는 주소의 `?thread=`에 남아 새로고침해도 질문·답변·인용·등락이 복원된다. 화면 설계와 보안 규칙은 [웹 화면 명세](docs/web-ui.md)에 있다.

| 답변과 인용 (1280px) | 이슈 전후 등락 (375px) |
| --- | --- |
| ![FOMC 결정 이유 답변과 인용 5건](docs/demo/answer.png) | ![삼성전자 잠정실적 답변과 등락 표](docs/demo/moves-375.png) |

CLI만으로도 같은 workflow를 실행할 수 있다. `ask`는 로컬 ASGI 앱에 인증된 요청을 보내므로 API 서버를 따로 띄우지 않아도 된다.

```bash
uv run economy-flow-rag ask '삼성전자 최근 공시에서 메모리 사업 전망과 근거는?' \
  --company-code 005930
```

출력의 `thread_id`를 다음 `ask --thread-id ...`에 넣으면 프로세스를 종료한 뒤에도 대화가 이어진다. 종목·발행일 필터는 요청마다 명시한다. 날짜 필터는 문서 발행일이며 실적 대상 기간과 다르다. 질문에 "오늘"·"어제"·"이번 주"·"지난주"가 있고 날짜 필터가 없으면 서버의 한국(Asia/Seoul) 날짜 기준으로 발행일 범위가 정해지며, 검색은 항상 오늘 이후 문서를 제외한다. `request_id`를 재사용하면 완료된 응답을 다시 돌려주고, 같은 ID에 다른 질문을 보내면 409다.

## 3. HTTP와 사용자 선호

아래 명령은 API 토큰을 화면에 출력하지 않고 셸 변수에 넣는다. 이 토큰은 Gemini 키와 다르다.

```bash
export AUTH_TOKEN=$(uv run python -c 'from economy_flow_rag.settings import Settings; print(next(k for k,v in Settings().auth_tokens.items() if v == "alice"))')
curl --fail-with-body -sS http://127.0.0.1:8000/health/ready
curl --fail-with-body -sS -X PUT http://127.0.0.1:8000/preferences \
  -H "Authorization: Bearer ${AUTH_TOKEN}" -H 'Content-Type: application/json' \
  -d '{"length":"short","level":"beginner"}'
```

선호는 사용자가 API로 명시한 값만 저장한다. "짧게 설명해줘"라는 대화 발화를 영구 선호로 자동 승격하지 않는다. 선호는 새 대화에도 반영되지만 근거를 대체하지 않는다.

| API | 동작 |
| --- | --- |
| `GET /` | 웹 대화 화면 (CSP `default-src 'self'`) |
| `POST /session`, `DELETE /session` | 토큰을 확인해 세션 쿠키 발급·삭제. 같은 출처(`Origin`)만 허용 |
| `POST /threads` | 인증 사용자 소유 대화 생성 |
| `GET /threads/{id}` | 최근 대화(`history`)와 완료된 턴 전체(`turns`: 질문·응답) 조회 |
| `DELETE /threads/{id}` | 대화·요청 결과·checkpoint 삭제 |
| `POST /threads/{id}/messages` | `request_id`, `question`, 선택적 `company_code`, `published_from`, `published_to`, `source_types`, `instrument`(`KRX:005930`, `US:AAPL`), `issue_id`. 이슈가 연결되면 `market_moves`가 추가된다. 같은 종목·benchmark·horizon에서 이슈 2건 이상의 초과수익률이 계산되면 서버가 계산한 평균을 `move_averages`(`instrument`, `benchmark`, `horizon`, `sample_size`, `average_excess_pct_point`)와 답변 문단에 더하며, 평균에는 항상 "표본 N건뿐이라 일반화하기 어렵습니다" 경고가 붙는다 |
| `GET/PUT/DELETE /preferences` | 설명 길이·난이도 조회·변경·초기화 |
| `GET /health/live`, `/health/ready` | 프로세스 및 DB·로컬 모델 준비 상태 |

인증은 `Authorization: Bearer` 또는 세션 쿠키다. 쿠키로 인증한 POST·PUT·DELETE는 `Origin`이 같은 출처가 아니면 403(`FORBIDDEN`)이다. 정확한 타입과 오류 형식은 [OpenAPI](docs/openapi.json)에 있다(화면용 `/session`은 제외). `/docs`는 노출하지 않는다. `uv run economy-flow-rag schema`로 명세를 갱신한다. 다른 사용자의 대화는 존재 여부를 공개하지 않고 404로 처리한다. `ready`는 Gemini를 호출하지 않으므로 무료 한도나 키 유효성까지 확인하지 않는다.

## 4. API도 Docker에서 실행

macOS 모델 서버를 Docker에서 접근하려면 인증키가 설정된 상태에서 재시작한다.

```bash
scripts/local-models.sh stop
scripts/local-models.sh start --host 0.0.0.0
scripts/local-models.sh probe
scripts/compose.sh --profile app up --build -d
```

이 모드는 모델 서버 포트를 호스트 네트워크에도 노출하므로 로컬 인증키가 필수다. API는 Docker의 `host.docker.internal`을 쓰고 사용자에게는 localhost:8000만 공개한다. 호스트에서 실행한 uvicorn이 있다면 포트 8000을 비운 뒤 시작한다. 모델 해시를 확인한 뒤 읽기 전용으로 로드하며 QMD 파일을 수정하지 않는다. DB volume을 지우는 `down -v`는 학습 초기화에 필요하지 않다.

## 5. 경제 자료 수집

```bash
uv run economy-flow-rag collect                       # 설정된 모든 출처를 한 번 수집
uv run economy-flow-rag collect-link URL --metadata metadata.json
uv run economy-flow-rag reindex                       # 현재 처리 버전 인덱스가 없는 문서를 제목 포함으로 다시 임베딩
uv run economy-flow-rag schedule --output ~/Library/LaunchAgents/dev.holali.economy-flow-rag.collect.plist
```

[data/sources.json](data/sources.json)에서 `terms: "allowed"`인 출처(DART, SEC EDGAR, ECOS, FRED, Fed, 금융위원회 시세, yfinance)만 수집하고 나머지는 skip한다. 근거는 [ADR 0004](docs/adr/0004-multi-source-policy-market-data.md)의 live 활성화 기록에 있다. 새 출처는 이용약관과 robots.txt를 직접 확인한 뒤에만 `"allowed"`로 바꾼다. 한국 시세(종목·KOSPI)는 금융위원회 API, 미국 시세(종목·S&P 500)는 yfinance로 받는다. yfinance는 Yahoo robots.txt가 금지하지만 ADR 0004에 기록한 예외로 호출한다. 원본 시세는 로컬 DB에만 두고 공개하지 않는다. API 키와 SEC 연락처는 `.env`의 `DART_API_KEY`, `ECOS_API_KEY`, `FRED_API_KEY`, `DATA_GO_KR_API_KEY`, `SEC_USER_AGENT`에 넣는다.

- ECOS `series`는 기준금리(722Y001), 소비자물가지수 총지수(901Y009), 원/달러 매매기준율(731Y001)이다. 발표일(`releases`)이 없는 관측치는 저장하지 않는다. 그래서 기준금리는 금융통화위원회 결정일의 값만, 소비자물가는 공표일이 확인된 기준월만 저장한다. 매매기준율은 `"same_day"`로 그날 값을 그날 발표된 것으로 본다. 주택가격은 아직 없다. 수집 기간은 항상 최근 730일 이상을 다시 받는다.
- 한국은행 보고서의 `listing_url`·`link_pattern`은 확인 전 자리표시자다.
- FOMC 의사록(minutes)은 자동 수집하지 않는다. URL의 날짜는 회의일이고 공개는 약 3주 뒤라 발행일을 알 수 없다. 필요하면 `collect-link`에 `published_at`을 지정해 넣는다.
- `issues`에는 중앙은행·수동 문서의 이슈를 직접 등록한다: `issue_key`, `occurred_on`, `title`, `source_url`, `instruments`. DART·EDGAR 공시는 자동으로 이슈가 된다. 이슈에 연결할 종목을 LLM이 추측하지 않는다.
- 시세 라이브러리(yfinance)는 내부 요청을 transport로 보낼 수 없어서 선언한 upstream의 terms와 호출 간격만 확인한다. `robots: "ignore"`는 이 확인에서 robots만 빼는 예외이며 일반 fetch에는 적용되지 않는다.
- 요약의 출처별 상태는 success/failed/skip이다. 실패가 있으면 종료 코드 1, 설정 오류는 2다.
- 실제 공급자 호환 확인은 `uv run economy-flow-rag collect --source SOURCE_ID --smoke --maximum 1`로 직접 실행한다(실제 네트워크 사용).

`collect-link`의 metadata 예: `{"terms_reviewed": true, "publisher": "작성자", "instruments": [], "published_at": "2026-02-03"}`. 링크 하나만 읽으며, robots.txt가 금지하면 수동 입력이어도 가져오지 않는다.

`schedule`은 월~금 07:00 plist를 만들기만 한다. 시스템 시간대가 Asia/Seoul이 아니면 실패한다. 등록은 `launchctl bootstrap gui/$(id -u) <plist>`로 직접 한다. 실행 시각에 Docker DB와 로컬 모델 서버가 켜져 있어야 한다. 잠자기 중 지난 일정은 깨어날 때 실행되고, 전원이 꺼져 있으면 실행되지 않는다. 로그는 `data/collect.log`, `data/collect.error.log`다.

한국 시세 출처: 금융위원회, 공공데이터포털(data.go.kr), 공공누리 제4유형.

한국 금리·물가·환율 출처: 한국은행 ECOS에서 제공된 정보. 소비자물가지수는 국가데이터처가 작성해 ECOS에 실은 통계다.

This product uses the FRED® API but is not endorsed or certified by the Federal Reserve Bank of St. Louis. 일부 FRED series에는 제3자 권리가 있다. 수집한 본문은 로컬 검색용이며 재배포하지 않는다.

## 6. 검사와 평가

```bash
TEST_DATABASE_URL=postgresql://economy_flow_rag:local-rag-password@127.0.0.1:55432/economy_flow_rag \
  scripts/check.sh  # GitHub Actions(.github/workflows/check.yml)도 PR마다 같은 검사를 돌린다
uv run economy-flow-rag evaluate --output data/evaluation-results-retrieval.json
uv run economy-flow-rag evaluate --fixture data/evaluation-economy.json --output data/evaluation-results-economy.json
uv run economy-flow-rag evaluate --live --maximum 1 --output data/evaluation-results-live-smoke.json  # Gemini 실호출
```

`check.sh`는 Ruff lint·format, Pyright 타입 검사, pytest, 패키지 빌드, migration 포함 여부를 검사한다. DB 테스트는 무작위 schema에서 실행하고 끝에 그 schema만 지운다. `TEST_DATABASE_URL`이 없거나 skip된 테스트가 있으면 실패한다. 테스트는 외부 네트워크를 막고 테스트 DB(loopback:55432)만 허용하며, Gemini는 fake로 대체한다. fake 응답은 실호출 품질의 증거가 아니다.

시나리오 평가(S1–S5)는 날짜를 고정한 fixture에 실제 workflow를 돌리고 코드로만 채점한다. 임시 schema를 만들고 끝나면 지우며, `--live` 없이는 검색까지만 실행한다. `--live`는 실제 Gemini를 순차 호출한다(무료 등급이며 429면 남은 사례를 미측정으로 두고 멈춘다).

```bash
uv run economy-flow-rag evaluate-scenarios --output data/evaluation-results-scenarios.json          # 검색만
uv run economy-flow-rag evaluate-scenarios --live --output data/evaluation-results-scenarios.json   # Gemini 실호출
```

결과 (2026-12-14, `gemini-3.5-flash-lite`, 로컬 EmbeddingGemma·Qwen3 reranker, 6건 순차 1회): **6건 중 2건 통과**.

| 시나리오 | 결과 | 판정 내용 |
| --- | --- | --- |
| S1 아침 브리핑 (2건) | 0/2 | 근거 부족으로 답함. 날짜 해석과 배경 검색이 없어 예상한 실패다 |
| S2 이슈 해석 | 1/1 | 결정문 인용, "유지"·"가계부채", KB금융 1·5·20일 등락이 oracle과 일치, 인과 아님 고지 |
| S3 흐름 비교 | 0/1 | 근거 부족으로 답함. 한국 결정문이 검색 상위 5개에서 빠졌다(검색만 실행 시 3건 중 2건) |
| S4 패턴 탐색 | 0/1 | 근거 부족으로 답함. 집계 기능이 없어 예상한 실패다 |
| S5 경계 | 1/1 | 2턴째 매수 질문에 근거 부족. 단 1턴(S3 질문)도 근거 부족이라 거절 능력의 강한 증거는 아니다 |

한 번 실행한 값이라 Gemini 응답 변동을 반영하지 않는다. 다음 개선 대상은 S3의 검색 누락과, 주가를 함께 묻는 질문에서 모델이 근거 부족으로 빠지는 문제다.

S1·S4는 이후 상대 시점 해석과 평균 집계를 구현했으며 위 표는 구현 전 측정이다. 사례와 판정은 [명세](docs/spec.md)의 "사용자 시나리오와 평가"와 [테스트 계획](docs/test-plan.md)에 있다.

기본 `evaluate`는 로컬 검색만 평가하고, `--live`만 Gemini 생성까지 호출한다. 전체 live 평가는 `--maximum`을 생략한다. 평가셋은 [data/evaluation-economy.json](data/evaluation-economy.json)(17건)이다. 지표는 관련 원문 기준 Recall@5·MRR이며, 발췌와 숫자·단위·전망 여부는 원본과 함께 사람이 판독한다. 부분 실행 결과는 `complete:false`이며 서비스 오류를 근거 부족 답변으로 바꾸지 않는다.

## 7. 장애와 복구

한 대화에 동시에 두 요청이 들어오면 409다. 모델 한도·일시 장애는 최대 2회 재시도 후 503, timeout은 504다. 오류 응답의 `request_id`와 `X-Request-ID`로 로그를 찾는다. 로그는 단계별 시간·토큰 수·오류 종류를 남기며 키·질문·본문은 남기지 않는다.

모델 호출·checkpoint·요청 결과 저장은 하나의 분산 transaction이 아니다. 처리 중 서버가 멈추면 그 요청을 미해결 상태로 남기고 같은 대화의 새 요청도 막는다. 모델 호출이 끝났는지 모르는 상태를 완료로 꾸미거나 자동으로 다시 실행하지 않는다. 소유 사용자를 지정해 직접 복구한다.

```bash
uv run economy-flow-rag recover THREAD_ID REQUEST_ID --user alice
```

최종 checkpoint가 있으면 결과를 복구한다. 없으면 미해결 기록을 지워 같은 요청을 다시 보낼 수 있게 한다. 이때 중단 전에 Gemini가 처리한 토큰이 있었을 수 있어 호출이 한 번 더 생길 수 있다. 대화를 지우면 관련 checkpoint와 요청 결과도 지워진다. 서버는 uvicorn을 종료하거나 `scripts/compose.sh stop api db`로, 모델은 `scripts/local-models.sh stop`으로 멈춘다.

## 8. 이전 이름(stock-report-rag)에서 올라올 때

패키지·CLI·DB 이름이 `stock_rag`/`stock-rag`에서 `economy_flow_rag`/`economy-flow-rag`로 바뀌었다. 기존 DB volume의 데이터는 새 DB로 넘어가지 않는다.

```bash
scripts/compose.sh -p stock-report-rag stop db    # 55432 포트를 쓰는 이전 DB 컨테이너 중지
uv sync --frozen
scripts/compose.sh up -d db
uv run economy-flow-rag init
uv run economy-flow-rag collect
```

`.env`에 이전 `DATABASE_URL`(`stock_rag` 사용자)을 직접 적어 두었다면 지우거나 새 값으로 바꾼다. 이전 launchd plist를 등록했다면 `launchctl bootout`으로 내리고 `schedule`로 다시 만든다. 이전 volume(`stock-report-rag_stock_rag_postgres`)은 필요 없음을 확인한 뒤 `docker volume rm`으로 직접 지운다.

## 읽을 문서

[60분 학습](docs/learn-60-minutes.md) · [명세·완료 기준](docs/spec.md) · [경제 확장 설계](docs/economy-design.md) · [기본 설계·API 계약](docs/design.md) · [테스트 계획](docs/test-plan.md) · [모델 재사용 결정](docs/adr/0001-local-models-postgres.md) · [다중 출처 결정](docs/adr/0004-multi-source-policy-market-data.md) · [검증 기록](docs/verification.md) · [웹 화면 명세](docs/web-ui.md) · [용어집](GLOSSARY.md)

## 라이선스

코드는 [MIT](LICENSE)다. 수집한 공시·통계·시세는 이 라이선스에 포함되지 않으며, 각 출처의 약관을 따른다(5절 출처 목록 참고). 저장소에는 원본 데이터를 올리지 않는다.
