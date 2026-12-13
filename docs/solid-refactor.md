# 계약부터 읽는 RAG 구조로 정리한다

> 경제 흐름 RAG 전환·이름 변경(economy-flow-rag) 전의 기록이다. 본문의 `stock_rag`·`stock-rag` 경로와 명령은 당시 이름이다.

## 목표와 완료 기준

사용자가 요청한 작업은 타입 오류 수정과 SOLID 원칙에 따른 가독성 개선이다. 새 기능이나 프레임워크 전환은 포함하지 않는다. 먼저 현재 변경분을 cf3dc2d에 보존했다. 사용자 요청의 작업 전 커밋을 우선한 snapshot이며, 이 시점의 basedpyright는 17 errors·351 warnings로 실패한다. Ruff·format·mypy는 통과하고 실제 PostgreSQL을 사용하는 기존 테스트 38개가 통과했다.

- Ruff·formatter·strict mypy·basedpyright 오류 0을 만족한다. 경고와 오류를 구분하며 진단 규칙·검사 범위를 낮추거나 suppression으로 숨기지 않는다.
- 읽기 순서는 도메인 데이터 → 작은 Protocol/Callable 계약 → workflow → 실제 모델·검색 구현 → 앱 조립으로 만든다.
- 서로 다른 소비자가 사용하지 않는 메서드를 구현하도록 강제하지 않는다. 함수형 구현과 구조적 Protocol을 활용하며 불필요한 추상 기반 클래스·repository 계층을 만들지 않는다.
- 실제 구현과 테스트 대체 구현이 같은 계약을 만족해야 한다. 외부 모델을 호출하지 않고도 이 치환을 타입 검사와 동작 테스트로 검증한다.
- 공개 create_app 호출, CLI, OpenAPI, HTTP 응답·오류 코드, 원문 인용 검증, 검색 필터/RRF/리랭킹, timeout/재시도 횟수, 인증·소유권·멱등성·lock·checkpoint/recovery·cleanup을 보존한다.
- 기존 PostgreSQL 데이터와 checkpoint의 저장 형식·키를 보존한다. 새 DB migration이나 실제 코퍼스 재수집·Gemini 호출은 필요하지 않다.
- 설계·읽기 안내·검증 결과와 커밋이 같은 구조를 설명한다. 최종 fresh-context review와 verifier를 수행한다.

## 타입 오류 원인과 해결 방향

stubs/stock_rag의 자동 생성 .pyi가 이미 타입이 있는 자체 구현을 가린다. Database.thread_lock의 yield를 생략한 async 선언은 실제 async context manager와 다르게 해석되고, 자동 생성 파일은 LocalInference/Gemini의 client 속성을 누락한다. cf3dc2d에 원본을 보존한 뒤 자체 패키지의 중복 stub을 제거하고 src의 실제 타입을 검사한다. 제삼자 kiwipiepy stub은 유지한다. .pyi 전체를 gitignore하거나 타입 규칙을 낮추는 방식은 사용하지 않는다.

## 설계 원칙

- S: 데이터·계약·workflow·구현·조립의 변경 이유를 나눈다.
- O: 소비 코드 변경 없이 계약을 만족하는 모델·검색 구현을 주입한다.
- L: 실제 구현과 fake가 같은 입력·출력·오류 계약으로 치환되도록 검사한다.
- I: 문서 임베딩 소비자와 검색/재평가 소비자에 필요한 계약을 구분한다.
- D: workflow 등 상위 정책은 구체 Gemini/로컬 HTTP 구현이 아닌 계약에 의존한다. 구체 구현 선택은 앱 조립에 남긴다.

## 검증 계획

타입 수정은 기존 17개 오류 JSON(/tmp/stock-rag-solid-before.json)과 수정 후 동일 checker의 결과를 비교한다. 구조 변경은 매 단계 관련 단위/API 테스트와 타입 검사를 통과한 뒤 커밋한다. 최종 TEST_DATABASE_URL을 지정한 scripts/check.sh와 CLI schema 내보내기 비교, wheel migration 포함·크기 확인을 수행한다. checkpoint의 이전 wire 형식을 읽는 회귀 사례와 좁은 계약만 구현한 fake 치환 사례를 필요한 범위에서 추가한다. 실제 화면이 없는 API/CLI 구조 변경이므로 UI 영상은 대상이 아니다.

## 예상 커밋

1. fix(types): check application implementations instead of generated stubs
2. refactor(core): define domain types and focused dependency contracts
3. refactor(workflow): separate typed state and answer validation
4. docs(rag): explain SOLID contracts and implementation reading order

세부 파일 소유권과 계약은 read-only 설계 검토 후 구현 전에 확정한다. 원격 저장소는 없으므로 로컬 커밋까지 수행한다.

## 확정한 계약과 파일 경계

- domain.py는 Evidence와 HistoryMessage 등 workflow가 사용하는 데이터 의미를 소유한다. HTTP Pydantic 모델은 models.py에 유지한다.
- interfaces.py에 QuestionResolver·AnswerGenerator 및 둘을 합한 Generator, Retriever 함수 계약, EmbeddingIdentity·DocumentEmbedder·SearchInference·RuntimeInference를 정의한다. read-only fingerprint를 통해 불필요한 쓰기 계약을 요구하지 않는다.
- 문서 수집은 DocumentEmbedder만, 검색은 SearchInference만 요구한다. RuntimeInference는 검색과 health/aclose만 요구하고, 주입된 실제 구현의 내부 HTTP client를 소비자가 알 필요 없게 한다.
- workflow_state.py는 기존 checkpoint 키·JSON 표현을 유지하는 명시적 상태 타입과 직렬화 함수를 소유한다. answer_validation.py는 근거 검증을 소유한다. workflow.py는 네 단계 정책과 연결 순서에 집중한다.
- 구체 Gemini·LocalInference·SQL·Database의 선택과 소유 자원 종료는 api_runtime.py에 남긴다. 동적 상속·service locator·새 repository 계층을 도입하지 않는다.
- 기존 모듈에서 공개된 Evidence/Generator/State 등은 필요할 때 explicit re-export해 호출부 호환을 보존하고, 새 학습 경로는 canonical module을 안내한다. 데이터 저장 포맷 변경이나 API 계약 변화가 필요한 발견은 이번 리팩터링에 섞지 않는다.

## 실행 기록

- 작업 전 snapshot: cf3dc2d. 기존 .gitignore·공백 편집·생성 stub을 보존했다. 타입 검사 실패 상태를 커밋 메시지에 명시했다.
- 타입 수정: a64c0c5. basedpyright 17 errors·351 warnings → 0 errors·334 warnings. Ruff·format·mypy 통과. 체크 설정과 범위는 바꾸지 않았다.
- 계약 분리: 06bd7b4. 전체 PostgreSQL 테스트 40개 통과, mypy 17 source files 통과, basedpyright 0 errors·338 warnings. 새 fake의 readiness·cleanup과 문서 전용 계약을 실제 소비 코드로 확인했다. source와 테스트의 부가 경고는 최종 검사에서 별도 기록한다.
- 상태/검증 분리: 5687741. workflow.py에서 상태 선언과 원문 검증을 분리했다. 타입을 제외한 validate_answer/normalize 본문 AST는 cf3dc2d와 같고, 실제 이전 workflow가 저장한 1653-byte fixture를 PostgreSQL checkpoint로 복원한 후 다음 HTTP 질문에 이전 history가 전달되는 것을 확인했다. 전체 테스트 41개와 Ruff·format·mypy 통과, basedpyright 0 errors·336 warnings. 기존 OpenAPI 일치 테스트도 통과했다.
- 작업별 라우팅: explorer/implementer/verifier는 설정된 gpt-6-luna 역할, architect/reviewer는 gpt-6.1-sol 역할을 사용한다. 작은 범위만 전달하고 검사 결과를 재사용한다. 실행 시 역할 설정을 사용했으며 런타임이 실제 토큰·비용·유효 모델을 별도로 노출하지 않으므로 절감량을 수치로 주장하지 않는다. 전역 Codex 설정은 변경하지 않았다.
