# /src/services/llm/factory.py
"""Settings -> a LangChain chat model, for entry points to wrap in `LLMClient`.

Kept apart from `client.py` so the engine never imports it: `rag/` needs the wrapper,
not `config` or a provider SDK. Taking `Settings` as an argument is within the leaf
rule (D27); calling `get_settings()` here would not be.
"""

from langchain_core.language_models.chat_models import BaseChatModel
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
        )
    raise ValueError(f"Unsupported LLM provider: {llm.provider}")
