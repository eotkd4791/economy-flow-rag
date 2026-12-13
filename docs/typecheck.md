# 에디터와 프로젝트 타입 검사 정렬

> 경제 흐름 RAG 전환·이름 변경(economy-flow-rag) 전의 기록이다. 본문의 `stock_rag`·`stock-rag` 경로와 명령은 당시 이름이다.

## 문제와 완료 기준
mypy strict는 통과하지만 실제 Neovim basedpyright 1.40.2에서 오류가 발생한다. 명시적 프로젝트 Python으로 재현되므로 LSP 재설치가 아닌 코드 타입 표현과 검사 설정을 고친다.

`stubs/stock_rag/*.pyi`는 프로젝트의 `src/stock_rag/*.py` 구현을 다시 선언해 타입 검사에서 구현을 가린다. 자체 패키지는 구현 소스만 타입의 기준으로 사용하고, 제삼자 라이브러리의 보완 stub은 `stubs/`에 유지한다.

- API 계약·SQL 동작·checkpoint 저장 형태·재시도 동작을 유지한다.
- FastAPI 의존성을 정적 검사 가능한 Annotated로 표현한다.
- psycopg 행 타입과 프로젝트 소유 migration SQL의 신뢰 경계를 명시한다.
- LangGraph 부분 업데이트를 유지하며 필수 상태 조회가 타입 검사 가능하도록 표현한다.
- basedpyright의 기존 recommended 규칙을 낮추거나 진단을 억제하지 않는다. Python 3.12·로컬 venv·기존 stubs를 프로젝트 설정으로 지정한다.
- mypy·basedpyright 오류 0, 기존 28개 테스트, Ruff·빌드·실제 에디터 오류 진단을 확인한다. 비오류 경고는 오류와 구분해 보고한다.

## 구현 순서와 검증
1. 검사 설정·개발 의존성 고정 → 프로젝트 source/tests/검증 스크립트의 초기 진단 수 기록.
2. API 의존성 → DB 행/SQL 타입 → workflow 상태·반환 타입 → 타입 추론의 연쇄 오류 순으로 좁혀 수정.
3. check.sh에 basedpyright를 포함하고 기존 테스트와 에디터 진단을 확인한다.

예상 커밋: `fix(types): align annotations and checks with basedpyright`. 타입 수정 요청에서는 수정·검증까지 수행했고, 후속 fmcm 요청으로 이 변경을 커밋한다. push는 수행하지 않는다.

## 세부 결정
- `TurnInput`은 외부 입력과 선택적 이전 history, `State`는 resolve 이후 필요한 계산 결과, `StateUpdate`는 노드의 부분 반환이다. 첫 노드는 TurnInput을 읽고 이후 노드는 계산된 State를 읽는다. 기존 checkpoint의 key·value 표현은 유지한다.
- `row_factory=dict_row`인 연결만 `AsyncConnection[DictRow]`로 지정한다. 튜플 행을 쓰는 연결은 그대로 둔다.
- 프로젝트가 소유한 migrations 디렉터리의 SQL 문자열만 `LiteralString`으로 승격한다. 사용자 입력 SQL에는 적용하지 않는다. mypy는 LiteralString을 str로 취급하므로 파일 읽기의 object 경계를 거쳐 신뢰를 명시한다.
- `[tool.basedpyright]`에 규칙별 suppress나 severity 변경을 두지 않는다. `failOnWarnings=false`는 기존 비오류 경고를 CLI와 에디터에 계속 표시하되 새 check.sh의 실패 기준을 오류로 정한다. 기존 Any·외부 라이브러리 Unknown·사용하지 않은 반환값 경고 정리는 이번 수정 범위에서 제외한다.

## 검증 결과 (2026-11-17)
- 초기: source만 58 errors, source/tests/검증 스크립트를 합친 19개 파일에서 61 errors·382 warnings.
- 수정 후: mypy strict 오류 없음, basedpyright 19개 파일에서 0 errors·329 warnings, exit 0. 기존 규칙·경고 severity는 유지하고 비오류 경고를 실패 조건으로 삼지 않는 설정을 명시했다.
- 실제 PostgreSQL의 임시 schema를 사용한 기존 28개 테스트 전부 통과. 첫 실행은 DB 컨테이너가 중지돼 연결 실패했고, 기존 프로젝트 DB 컨테이너를 시작한 뒤 통과했다.
- OpenAPI JSON은 수정 전과 완전히 일치한다. Ruff lint·format, wheel/sdist 빌드, migration 패키징 검사와 git diff --check 통과.
- 독립 reviewer가 FastAPI DI·LangGraph 입력/계산 상태·history/checkpoint·SQL·다운로드 재시도 변경을 검토했고 수정이 필요한 correctness 이슈는 보고하지 않았다.
- Neovim에는 종료된 예전 basedpyright client의 진단과 현재 client의 이전 설정이 남아 있어, 프로젝트 client만 재시작하고 종료된 client의 프로젝트 진단 캐시를 정리했다. 다른 작업의 LSP 설정과 수정 중인 버퍼는 변경하지 않았다.
- 마지막 실제 Neovim 확인: 초기화된 프로젝트 basedpyright client에서 프로젝트 오류 진단 0개. 변경한 파일 중 저장되지 않은 수정이 없는 열린 버퍼만 다시 읽었고, 종료된 client의 진단 캐시만 제거했다. 경고는 에디터에서도 계속 표시된다.
