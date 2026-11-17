# ADR 0002: API 조립과 세 가지 HTTP 실행 책임을 분리한다

- 상태: 승인 (2026-11-17)
- 맥락: 292줄 api.py에서 create_app이 대부분의 보조 함수와 endpoint를 중첩 정의한다. 코드 학습 시 앱 구성·인증·오류 처리·실제 메시지 처리 사이를 반복해서 이동해야 한다.
- 결정: api.py는 조립, api_runtime.py는 자원 수명주기와 Runtime, api_http.py는 인증·로그·오류, api_routes.py는 endpoint 등록을 소유한다. 원래 factory 호출 방식과 앱별 설정의 범위를 보존한다.
- 대안: 같은 파일의 helper 추출은 책임 구분이 충분히 드러나지 않는다. route마다 파일을 만들거나 service/repository 계층을 추가하면 이 규모에서는 파일 이동과 추상화만 늘어난다. 수집·검색·workflow는 응집된 흐름이므로 이번에 분해하지 않는다.
- 결과: 작은 모듈 사이의 import가 늘어나지만, 자원 준비 → HTTP 정책 → 업무 endpoint라는 읽기 순서를 갖는다. 순환 import를 피하기 위해 추출한 정의를 조립 파일에서 다시 가져오지 않는다. ContextVar·logger를 복제하거나 앱 설정을 전역으로 이동하지 않는다.
