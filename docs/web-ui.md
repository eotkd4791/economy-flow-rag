# 웹 대화 화면 명세·설계

## 목적

로컬에서 띄운 API를 브라우저로 써 보는 대화 화면이다. 질문하면 답변, 검증된 인용, 이슈 전후 등락을 보여 주고, 같은 thread에서 후속 질문을 이어 간다. 공개 호스팅은 하지 않는다. 검색은 로컬 모델이, 저장은 로컬 DB가 맡기 때문이다. 공개용으로는 README에 데모 영상과 스크린샷을 둔다.

## 범위

- 포함
  - `GET /`의 정적 화면(HTML·CSS·JS 각 1개, 빌드 없음)
  - 쿠키 세션
  - thread 이어 가기와 새로고침 후 복원
  - 5가지 상태
- 제외
  - 출처·날짜 필터 입력
  - 선호 설정 화면
  - thread 목록
  - 스트리밍 응답
  - 공개 배포

## 완료 조건

| ID | 조건 | 확인 |
|---|---|---|
| W1 | `GET /`가 화면을 돌려준다. 응답에 `Content-Security-Policy: default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'`와 `X-Content-Type-Options: nosniff`가 붙는다. 정적 파일은 wheel에 포함된다. `/static`은 `web/static/`의 자산만 서빙하고 `/static/index.html`은 404다. | pytest, wheel 목록 |
| W2 | `POST /session {token}`은 설정된 토큰과 상수 시간으로 비교한다. 일치하면 `HttpOnly; SameSite=Strict; Path=/` 쿠키를 발급하고, https 요청이면 `Secure`도 붙인다. 틀리면 401이다. `DELETE /session`은 쿠키를 지운다. 두 요청 모두 `Origin`이 같은 출처가 아니면(없는 경우 포함) 쿠키를 건드리기 전에 403이다. JS는 토큰을 저장하지 않는다. 쿠키 값은 토큰과 다르다. | pytest |
| W3 | 기존 API 인증은 Bearer와 세션 쿠키를 모두 받는다. 쿠키 값은 토큰이 아닌 파생값이고 Bearer로는 401이다. 쿠키로 인증한 변경 요청(POST·PUT·DELETE)은 `Origin`이 같은 출처가 아니면 403이다. | pytest |
| W4 | thread id는 URL `?thread=<uuid>`에 둔다. 새로고침하면 `GET /threads/{id}`의 `turns`로 질문, 답변, 인용, 등락을 복원한다. "새 대화"를 누르면 새 thread를 만든다. | pytest, 브라우저 |
| W5 | 답변 하나에 본문, 인용(발행처·날짜·발췌·원문 링크), 등락 표를 보여 준다. 등락 표에는 "저장된 시세로 계산한 값이며 인과관계를 뜻하지 않습니다"를 함께 표시한다. 서버 문자열은 모두 `textContent`로 넣는다. | 브라우저, 코드 검토 |
| W6 | 상태 5가지를 구분한다. **빈 대화**(예시 질문 버튼), **로딩**(전송 비활성, `aria-busy`), **근거 부족**(`insufficient_evidence` 안내), **오류**(코드별 안내와 다시 시도), **인증 실패**(토큰 입력 폼). | 브라우저 스크린샷 |
| W7 | 375px와 1280px에서 가로 스크롤 없이 쓸 수 있다. 키보드만으로 토큰 입력, 질문 전송(Enter, 줄바꿈은 Shift+Enter), 새 대화, 로그아웃을 할 수 있다. 새 답변은 `aria-live`로 알린다. | 브라우저 |
| W8 | README에 스크린샷과 로컬 데모 영상(GIF)을 넣는다. | README |

## 설계

### 세션 쿠키

- 쿠키 이름은 `efr_session`이고, 값은 토큰 그대로가 아니라 토큰으로 만든 파생값이다(HMAC-SHA256, 키는 토큰, 메시지는 고정 라벨). 서버는 설정된 각 토큰의 파생값과 상수 시간으로 비교해 사용자를 찾으므로 세션 저장소가 필요 없다. 파생값은 Bearer 토큰으로는 통하지 않는다. HttpOnly라서 페이지 JS(XSS 포함)가 읽을 수 없다.
- 파생하는 이유: 쿠키는 포트별로 격리되지 않는다. 같은 호스트의 다른 로컬 서버도 이 쿠키를 받는데, 값이 토큰 그대로면 그 서버가 `Authorization: Bearer`로 재사용해 Origin 검사를 우회할 수 있다.
- 남는 위험: 쿠키를 받은 다른 포트의 로컬 프로세스가 브라우저가 아닌 클라이언트로 그 값을 쿠키로 재전송하면 인증된다. `SameSite=Strict`와 원본 토큰을 노출하지 않는 것으로 줄였을 뿐이다. 완전히 격리하려면 https와 `__Host-` 접두사가 필요하고, localhost 범위에서는 하지 않는다.
- 만료는 브라우저 세션까지다(Max-Age 없음). 토큰을 바꾸면 파생값도 달라져 기존 쿠키는 바로 401이 된다.
- CSRF는 두 겹으로 막는다.
  - `SameSite=Strict`: 다른 사이트에서 시작한 요청에는 쿠키가 실리지 않는다.
  - 쿠키 인증 변경 요청과 `POST·DELETE /session`의 `Origin` 검사: 같은 사이트의 다른 포트에서 오는 요청을 막는다. 로그인 CSRF(공격자 토큰으로 피해자를 로그인시키는 공격)도 이 검사로 막는다.
- Bearer 요청에는 Origin 검사를 하지 않는다. 브라우저가 Bearer 토큰을 자동으로 붙이지 않기 때문이다.

### 대화 복원

LangGraph checkpoint의 `history`에는 본문만 있고 최근 4턴으로 잘린다. 그래서 복원에는 이미 응답 전체를 저장하는 `message_requests`를 쓴다.
- migration으로 `question` 열을 추가한다.
- `GET /threads/{id}`는 기존 `history`에 더해 `turns: [{request_id, question, response}]`를 완료된 요청 순서대로 돌려준다.
- `question` 열이 생기기 전에 만든 행은 `question`이 null이다.

### 화면 상태 소유

| 상태 | 위치 |
|---|---|
| thread id | URL(공유·새로고침 대상) |
| 인증 | HttpOnly 쿠키(서버) |
| 입력 중인 질문, 로딩 여부 | 페이지 메모리 |

## 테스트 계획

- pytest(fake generator, 네트워크 차단)
  - W1 헤더
  - W2 세션 발급, 거부, 삭제
  - W3 쿠키 인증, Origin 거부, Bearer 유지
  - W4 `turns`
- 브라우저(Playwright, 실제 로컬 서버와 모델)
  - W5~W7을 375px와 1280px에서 확인한다.
  - 상태마다 스크린샷을 남긴다.
  - 같은 흐름을 녹화해 데모 GIF를 만든다.
