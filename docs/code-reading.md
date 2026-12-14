# 역할과 데이터부터 읽는 순서

## 먼저 어떤 입력과 출력이 오가는지 본다

1. [domain.py](../src/economy_flow_rag/domain.py)의 Evidence·HistoryMessage와 [models.py](../src/economy_flow_rag/models.py)의 MessageInput·Preferences·AnswerDraft를 읽는다. 근거에는 원문·문서(`report_id`)·발행일·페이지가 있고 대화 문맥에는 role/content가 있다. 요청·설명 선호·초안의 모양을 먼저 파악한다.
2. [interfaces.py](../src/economy_flow_rag/interfaces.py)를 읽는다. QuestionResolver는 질문과 최근 대화를 독립 질의로, AnswerGenerator는 질문·근거·선호를 답변 초안으로 바꾼다. Retriever는 독립 질의와 요청 필터를 근거 목록으로 바꾸는 비동기 함수다.
3. [workflow_state.py](../src/economy_flow_rag/workflow_state.py)에서 각 단계가 공유하는 상태와 PostgreSQL에 남기는 표현을 읽는다. JSON으로 저장되는 date·UUID는 문자열이다.
4. [workflow.py](../src/economy_flow_rag/workflow.py)에서 resolve → retrieve → generate → validate 연결과 상태 갱신을 따라간다. 이 시점에는 실제 Google SDK나 SQL을 읽지 않아도 된다.

## 그다음 계약을 만족하는 구현을 읽는다

- 검색의 구현은 [retrieval.py](../src/economy_flow_rag/retrieval.py)다. Kiwi 키워드·pgvector 정확 검색 → RRF → 로컬 rerank를 수행한다.
- 생성의 구현은 [generation.py](../src/economy_flow_rag/generation.py)의 `ModelGenerator`다. 질문 해석과 근거 기반 초안을 만들고 quote_index를 원문에 매핑한다. 모델 호출은 `StructuredModel` Protocol 뒤에 있고, 실제 구현은 [gemini.py](../src/economy_flow_rag/gemini.py)와 [anthropic_model.py](../src/economy_flow_rag/anthropic_model.py) 어댑터다. 공급자는 [generation_factory.py](../src/economy_flow_rag/generation_factory.py)가 `GENERATION_PROVIDER`로 고른다(ADR 0007).
- 로컬 모델의 구현은 [inference.py](../src/economy_flow_rag/inference.py)다. HTTP 모델 identity·차원·정규화·리랭커 인덱스를 검사한다.
- 출처 검증의 구현은 [answer_validation.py](../src/economy_flow_rag/answer_validation.py)다. 출력 schema가 맞는 것과 인용이 실제 검색 원문에 존재하는 것은 별개의 검사다. 검증 통과는 주장의 의미적 정답을 보장하지 않는다.
- [api_runtime.py](../src/economy_flow_rag/api_runtime.py)가 실제 구현을 선택하고 준비·종료한다. [api_routes.py](../src/economy_flow_rag/api_routes.py)에서 lock → claim → workflow → complete 순서를 읽고, [database.py](../src/economy_flow_rag/database.py)에서 저장·멱등성·복구를 확인한다.

## SOLID를 이 코드에서 읽는 법

| 원칙 | 실제 구분 | 읽으면서 확인할 점 |
| --- | --- | --- |
| S, 단일 책임 | 데이터·계약·workflow·검증·구체 구현·조립 | Google SDK 변경이 출처 검증 규칙을 바꾸는가? 서로 다른 변경 이유를 나눈다. |
| O, 개방 폐쇄 | Generator·Retriever 주입 | 새로운 생성기나 검색기를 추가할 때 workflow에 공급자별 if문을 늘리지 않는다. |
| L, 리스코프 치환 | 실제 구현과 테스트 fake의 구조적 호환 | 메서드 이름뿐 아니라 비동기 반환값·필터 의미·오류 계약도 같아야 한다. |
| I, 인터페이스 분리 | DocumentEmbedder / SearchInference / RuntimeInference | 문서 수집기는 질문 임베딩·리랭킹·health 메서드를 구현할 필요가 없다. |
| D, 의존 역전 | 상위 흐름이 Protocol을 사용하고 runtime이 구현 선택 | workflow는 생성 공급자나 로컬 HTTP 설정을 알 필요가 없다. |

Protocol은 상속용 클래스 계층을 강제하지 않는다. 필요한 메서드와 속성을 만족하는 객체를 넣으면 된다. 단순한 Retriever는 Callable로 유지한다. 이 프로젝트에 새로운 service/repository 계층이나 LangChain 전환은 도입하지 않았다.

## 타입 선언과 저장 형식은 구분한다

자체 패키지의 타입 원본은 src/economy_flow_rag의 .py다. 중복 생성한 stubs/economy_flow_rag/*.pyi는 구현을 가리고 오래된 선언을 검사하게 하므로 유지하지 않는다. stubs/kiwipiepy는 제삼자 라이브러리의 부족한 타입을 보완하므로 유지한다.

checkpoint에 새 Python 객체를 저장하거나 필드 이름을 바꾸는 것은 타입 정리와 다른 migration이다. 이번 변경은 기존 dict/list/string 표현과 빈 상태를 유지한다. API 계약과 기존 대화·요청 복구를 테스트로 확인한다. 타입 경고와 타입 오류의 검사 기준은 [타입 검사 기록](typecheck.md)에 있다.
