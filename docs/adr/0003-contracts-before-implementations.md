# ADR 0003: 작은 Protocol과 데이터 계약을 구현보다 먼저 읽는다

- 상태: 채택 (2026-11-22)
- 맥락: 사용자 목표는 타입 오류를 없애고, 추상적인 역할부터 이해한 뒤 구현을 따라가는 코드 학습이다. 기존 Generator/Inference 계약이 workflow/retrieval 구현 안에 섞여 있고, Inference는 수집 소비자에게 사용하지 않는 검색 메서드까지 요구한다. 자동 생성한 자체 .pyi는 실제 소스와 다른 별도 타입 원본을 만들어 17개 오류를 유발한다.
- 결정: 자체 생성 stub 대신 타입이 있는 src를 검사한다. domain.py에 데이터, interfaces.py에 소비자별 Protocol/Callable, workflow_state.py에 저장 호환 상태 타입, answer_validation.py에 원문 검증을 둔다. composition root만 구체 모델을 선택한다. 상속을 요구하지 않는 구조적 Protocol과 실제 fake 치환 테스트로 SOLID를 적용한다.
- 보존: API/CLI, 모델·검색 알고리즘, 명시적 재시도/timeout, 인증·멱등성·lock, 기존 checkpoint의 dict/list/string/빈 dict 표현과 필드 이름. LangChain 전환·DB migration·코퍼스 재수집은 하지 않는다.
- 대안: 모든 역할에 추상 기반 클래스와 service/repository 계층을 추가하면 파일 탐색과 구현량이 증가하고 잠금·checkpoint 순서가 바뀔 위험이 있다. 모든 로직을 framework chain에 숨기면 학습하려는 SQL·모델 호출이 덜 드러난다. 생성 stub을 수정해 병행 유지하면 같은 선언을 두 곳에서 계속 맞춰야 한다.
- 결과: 직접 소유하는 데이터 계약과 작은 Protocol이 늘지만, 학습자는 구현 세부 없이 역할을 먼저 읽을 수 있다. 실제 구현과 대체 구현이 타입과 동작 양쪽에서 호환되는지 검사한다. 경고 수는 오류와 분리해 보고하며 검사 설정을 낮추지 않는다.
