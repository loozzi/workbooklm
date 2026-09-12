# /src/services/llm/client.py   

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_openai import ChatOpenAI

from config import Settings


def create_openai_client(settings: Settings) -> ChatOpenAI:
    """Return a langchain LLM instance for the configured provider."""
    api_key = settings.llm.api_key

    return ChatOpenAI(
        api_key=api_key,
        base_url=settings.llm.base_url,
        model_name=settings.llm.model,
        temperature=settings.llm.temperature,
        max_completion_tokens=settings.llm.max_tokens,
    )   

def get_llm(settings: Settings) -> BaseChatModel:
    """Return a langchain LLM instance for the configured provider."""

    if settings.llm.provider == "openai":
        return create_openai_client(settings)
    else:
        raise ValueError(f"Unsupported LLM provider: {settings.llm.provider}")
