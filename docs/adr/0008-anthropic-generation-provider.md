# ADR 0008: Claude Haiku 5.5를 두 번째 생성 공급자로 추가한다

- 상태: 채택 (2026-12-14)
- 맥락: ADR 0007로 생성 모델이 `StructuredModel` 뒤에 놓였고, 이 경계에 두 번째 공급자를 꽂아 교체가 실제로 되는지 보인다.
- 결정: `anthropic_model.py`의 `AnthropicModel`이 `anthropic.AsyncAnthropic`의 `messages.create`에 `output_config.format`(스키마는 `anthropic.transform_schema`로 변환)을 실어 구조화 출력을 받고, 검증 전에 `stop_reason`을 확인한다. `GENERATION_PROVIDER=anthropic`으로 고르고 기본 모델은 `claude-haiku-5-5`(`ANTHROPIC_MODEL`)다. `thinking={"type":"adaptive"}`를 쓰고 `output_config`의 effort는 `ANTHROPIC_EFFORT`(low|medium|high|xhigh|max, 기본 `low`)로 정한다. 질의 해석과 근거 인용 선택은 짧은 구조화 작업이라 `low`로 충분하다고 보고 시작하며, 품질이 부족하면 올린다. adaptive thinking은 `max_tokens`를 같이 쓰므로 호출자가 준 값에 4096을 더해 요청한다. Haiku 5.5는 `temperature`를 거절(400)하므로 보내지 않는다.
- 재시도: Gemini 어댑터와 같다. SDK 재시도는 끄고(`max_retries=0`) 어댑터가 timeout·연결 오류·408·409·429·5xx(529 포함)를 `MAX_RETRIES`까지 재시도한다. 마지막 429는 `GenerationQuota`, 그 밖의 4xx·인증 실패·`stop_reason=refusal`은 `GenerationRejected`, timeout은 `GenerationTimeout`, 빈 출력·잘린 출력(`max_tokens`)·검증 실패는 `GenerationError`다.
- 자격 증명: 키 설정을 새로 만들지 않고 SDK의 기본 탐색(`ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ant auth login` 프로필)에 맡긴다. 그래서 `generation_key_error`는 anthropic에 대해 None이며, 자격 증명이 없으면 호출 시점에 `GenerationRejected`로 드러난다.
- 평가 기록: 공급자와 무관한 `generation_model` 키를 `gemini_model` 옆에 추가한다(gemini는 `GEMINI_MODEL`, anthropic은 `ANTHROPIC_MODEL`, fake나 검색 전용은 None). `gemini_model`은 기록 호환성을 위해 그대로 두며 anthropic일 때 None이다. 어댑터 호출 로그 이벤트는 `model_call`이고 Gemini의 `gemini_call`은 바꾸지 않았다.
- 대안: 전용 키 설정(`ANTHROPIC_API_KEY`를 `Settings`에 두고 `--live`에서 사전 검사)은 `ant auth login` 프로필을 쓸 수 없게 하므로 제외했다. `gemini_model`을 `generation_model`로 바꾸는 방안은 기존 평가 기록과의 호환 때문에 제외했다. SDK 자체 재시도는 Gemini 어댑터와 재시도 정책·오류 매핑을 맞추려고 껐다. effort는 비용과 지연을 줄이려고 `low`를 기본으로 하고, 품질이 부족하면 `ANTHROPIC_EFFORT`로 올린다.
- 결과: 새 공급자 추가가 어댑터, `Settings`, factory 분기(`build_model`, `generation_key_error`, `generation_model`)로 끝났다. `generation_model`과 `generator_model`은 `isinstance` 검사라 pyright가 누락을 잡지 않는다.
