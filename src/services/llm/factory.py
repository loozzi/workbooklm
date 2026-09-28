# /src/services/llm/factory.py

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI

from config import Settings


def build_chat_model(settings: Settings) -> BaseChatModel:
    """Build the configured chat model. Long-lived: it owns the HTTP connection pool."""
    llm = settings.llm
    if llm.provider == "openai":
        return ChatOpenAI(
            api_key=llm.api_key,
            base_url=llm.base_url,
            model=llm.model,
            temperature=llm.temperature,
            max_completion_tokens=llm.max_tokens,
            stream_usage=True,
        )
    if llm.provider == "ollama":
        return ChatOllama(
            base_url=llm.base_url,
            model=llm.model,
            temperature=llm.temperature,
            num_predict=llm.max_tokens,
        )
    raise ValueError(
        f"Unsupported LLM provider: {llm.provider} "
        "(no chat model is wired for it in services/llm/factory.py)"
    )
