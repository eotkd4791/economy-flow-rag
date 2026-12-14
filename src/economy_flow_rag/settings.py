from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = (
        "postgresql://economy_flow_rag:local-rag-password@127.0.0.1:55432/economy_flow_rag"
    )
    generation_provider: Literal["gemini", "anthropic"] = "gemini"
    gemini_api_key: SecretStr = SecretStr("")
    gemini_model: str = "gemini-3.5-flash-lite"
    anthropic_model: str = "claude-haiku-5-5"
    anthropic_effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    auth_tokens: dict[str, str] = Field(default_factory=dict, repr=False)
    embedding_url: str = "http://127.0.0.1:8091"
    reranking_url: str = "http://127.0.0.1:8092"
    local_model_api_key: SecretStr = SecretStr("")
    embedding_dimension: int = Field(default=768, ge=768, le=768)
    http_timeout: float = Field(default=30, gt=0, le=120)
    max_retries: int = Field(default=2, ge=0, le=2)
    dart_api_key: SecretStr = SecretStr("")
    ecos_api_key: SecretStr = SecretStr("")
    fred_api_key: SecretStr = SecretStr("")
    data_go_kr_api_key: SecretStr = SecretStr("")
    sec_user_agent: str = ""
    market_provider_krx: Literal["datagokr", "pykrx", "fdr"] = "datagokr"
    market_provider_us: Literal["yfinance"] = "yfinance"

    @field_validator("auth_tokens")
    @classmethod
    def validate_tokens(cls, value: dict[str, str]) -> dict[str, str]:
        if any(len(token) < 24 or not user or len(user) > 128 for token, user in value.items()):
            raise ValueError("Tokens must have at least 24 characters and a nonempty user ID")
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
