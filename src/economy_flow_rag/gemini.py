import asyncio
import json
import logging
import time

import httpx
from google import genai
from google.genai import errors, types
from pydantic import ValidationError

from economy_flow_rag.generation import (
    GenerationError,
    GenerationQuota,
    GenerationRejected,
    GenerationTimeout,
    ResponseModel,
)
from economy_flow_rag.settings import Settings

logger = logging.getLogger(__name__)


class Gemini:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.client = genai.Client(
            api_key=settings.gemini_api_key.get_secret_value() or "not-configured",
            http_options=types.HttpOptions(
                timeout=int(settings.http_timeout * 1000),
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )

    async def structured(
        self,
        system: str,
        content: str,
        schema: type[ResponseModel],
        max_tokens: int,
    ) -> ResponseModel:
        if not self.settings.gemini_api_key.get_secret_value():
            raise GenerationRejected("GEMINI_API_KEY is not configured")
        for attempt in range(self.settings.max_retries + 1):
            started = time.monotonic()
            try:
                async with asyncio.timeout(self.settings.http_timeout):
                    response = await self.client.aio.models.generate_content(
                        model=self.settings.gemini_model,
                        contents=content,
                        config=types.GenerateContentConfig(
                            system_instruction=system,
                            response_mime_type="application/json",
                            response_json_schema=schema.model_json_schema(),
                            max_output_tokens=max_tokens,
                            temperature=0,
                        ),
                    )
                usage = response.usage_metadata
                logger.info(
                    "gemini_call",
                    extra={
                        "stage": schema.__name__,
                        "duration_ms": round((time.monotonic() - started) * 1000),
                        "input_tokens": usage.prompt_token_count if usage else None,
                        "output_tokens": usage.candidates_token_count if usage else None,
                    },
                )
                if not response.text:
                    raise GenerationError("Gemini returned no structured text")
                return schema.model_validate_json(response.text)
            except (TimeoutError, httpx.TimeoutException) as error:
                if attempt == self.settings.max_retries:
                    raise GenerationTimeout("Gemini request timed out") from error
            except httpx.TransportError as error:
                if attempt == self.settings.max_retries:
                    raise GenerationError("Gemini connection failed") from error
            except errors.APIError as error:
                if error.code not in (429, 500, 502, 503, 504):
                    raise GenerationRejected("Gemini rejected the request") from error
                if attempt == self.settings.max_retries:
                    if error.code == 429:
                        raise GenerationQuota("Gemini quota limit reached") from error
                    raise GenerationError("Gemini is unavailable") from error
            except (ValidationError, json.JSONDecodeError) as error:
                raise GenerationError("Gemini returned invalid structured output") from error
            await asyncio.sleep(0.5 * 2**attempt)
        raise GenerationError("Gemini unavailable")

    async def aclose(self) -> None:
        await self.client.aio.aclose()
        self.client.close()
