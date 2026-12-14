import asyncio
import logging
import time

import anthropic
from anthropic.lib._parse._transform import transformed_json_schema
from pydantic import TypeAdapter, ValidationError

from economy_flow_rag.generation import (
    GenerationError,
    GenerationQuota,
    GenerationRejected,
    GenerationTimeout,
    ResponseModel,
)
from economy_flow_rag.settings import Settings

logger = logging.getLogger(__name__)

THINKING_HEADROOM = 4096
RETRYABLE_STATUS = frozenset({408, 409, 429})
NO_CREDENTIALS = "Claude credentials are not available"
AUTH_TYPE_ERROR_PREFIX = "Could not resolve authentication method"


class AnthropicModel:
    """Claude adapter; credentials come from the SDK's own resolution, not from Settings."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.client: anthropic.AsyncAnthropic | None
        try:
            self.client = anthropic.AsyncAnthropic(timeout=settings.http_timeout, max_retries=0)
        except anthropic.AnthropicError:
            self.client = None

    async def structured(
        self,
        system: str,
        content: str,
        schema: type[ResponseModel],
        max_tokens: int,
    ) -> ResponseModel:
        """Adaptive thinking counts toward max_tokens, so THINKING_HEADROOM is added to the cap."""
        client = self.client
        if client is None:
            raise GenerationRejected(NO_CREDENTIALS)
        output_schema = transformed_json_schema(TypeAdapter(schema))
        for attempt in range(self.settings.max_retries + 1):
            started = time.monotonic()
            try:
                async with asyncio.timeout(self.settings.http_timeout):
                    response = await client.messages.create(
                        model=self.settings.anthropic_model,
                        max_tokens=max_tokens + THINKING_HEADROOM,
                        system=system,
                        messages=[{"role": "user", "content": content}],
                        thinking={"type": "adaptive"},
                        output_config={
                            "effort": self.settings.anthropic_effort,
                            "format": {"type": "json_schema", "schema": output_schema},
                        },
                    )
                logger.info(
                    "model_call",
                    extra={
                        "stage": schema.__name__,
                        "duration_ms": round((time.monotonic() - started) * 1000),
                        "input_tokens": response.usage.input_tokens,
                        "output_tokens": response.usage.output_tokens,
                    },
                )
                if response.stop_reason == "refusal":
                    raise GenerationRejected("Claude refused the request")
                if response.stop_reason == "max_tokens":
                    raise GenerationError("Claude output was cut off at max_tokens")
                text = next(
                    (block.text for block in response.content if block.type == "text"), None
                )
                if text is None:
                    raise GenerationError("Claude returned no structured output")
                return schema.model_validate_json(text)
            except (TimeoutError, anthropic.APITimeoutError) as error:
                if attempt == self.settings.max_retries:
                    raise GenerationTimeout("Claude request timed out") from error
            except anthropic.APIConnectionError as error:
                if attempt == self.settings.max_retries:
                    raise GenerationError("Claude connection failed") from error
            except anthropic.APIStatusError as error:
                if error.status_code not in RETRYABLE_STATUS and error.status_code < 500:
                    raise GenerationRejected("Claude rejected the request") from error
                if attempt == self.settings.max_retries:
                    if error.status_code == 429:
                        raise GenerationQuota("Claude quota limit reached") from error
                    raise GenerationError("Claude is unavailable") from error
            except ValidationError as error:
                raise GenerationError("Claude returned invalid structured output") from error
            except TypeError as error:
                if not str(error).startswith(AUTH_TYPE_ERROR_PREFIX):
                    raise
                raise GenerationRejected(NO_CREDENTIALS) from error
            except anthropic.AnthropicError as error:
                raise GenerationRejected("Claude request failed") from error
            await asyncio.sleep(0.5 * 2**attempt)
        raise GenerationError("Claude unavailable")

    async def aclose(self) -> None:
        if self.client is not None:
            await self.client.close()
