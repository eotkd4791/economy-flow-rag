from typing import assert_never

from economy_flow_rag.anthropic_model import AnthropicModel
from economy_flow_rag.gemini import Gemini
from economy_flow_rag.generation import ModelGenerator, StructuredModel
from economy_flow_rag.settings import Settings


def generation_key_error(settings: Settings) -> str | None:
    """Names the missing credential of the selected provider, or None when it is set."""
    match settings.generation_provider:
        case "gemini":
            if not settings.gemini_api_key.get_secret_value():
                return "Set GEMINI_API_KEY before using --live"
        case "anthropic":
            return None
        case _:
            assert_never(settings.generation_provider)
    return None


def build_model(settings: Settings) -> StructuredModel:
    match settings.generation_provider:
        case "gemini":
            return Gemini(settings)
        case "anthropic":
            return AnthropicModel(settings)
        case _:
            assert_never(settings.generation_provider)


def build_generator(settings: Settings) -> ModelGenerator:
    """The only place that picks a concrete generation provider."""
    return ModelGenerator(build_model(settings))


def generator_name(generator: object | None) -> str:
    """Names the provider adapter behind a generator for evaluation records."""
    if generator is None:
        return "none (retrieval only)"
    if isinstance(generator, ModelGenerator):
        return type(generator.model).__name__
    return type(generator).__name__


def generator_model(settings: Settings, generator: object | None) -> str | None:
    """The configured model name when a provider-backed generator is in use, else None."""
    if isinstance(generator, ModelGenerator) and isinstance(generator.model, Gemini):
        return settings.gemini_model
    return None


def generation_model(settings: Settings, generator: object | None) -> str | None:
    """The model id of the provider adapter in use, whichever provider it is."""
    if isinstance(generator, ModelGenerator):
        if isinstance(generator.model, Gemini):
            return settings.gemini_model
        if isinstance(generator.model, AnthropicModel):
            return settings.anthropic_model
    return None
