# /src/services/llm/factory.py
"""Settings -> a LangChain chat model, for entry points to wrap in `LLMClient`.

Kept apart from `client.py` so the engine never imports it: `rag/` needs the wrapper,
not `config` or a provider SDK. Taking `Settings` as an argument is within the leaf
rule (D27); calling `get_settings()` here would not be.

This is also where provider quirks live, and the reason they are not in `LLMClient`:
`stream_usage` is an OpenAI argument, and threading it through the wrapper would put
one provider's vocabulary on the call every other provider makes too.
"""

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
            # Explicit because it has to be: langchain-openai only turns this on by
            # itself when no base_url is set, and this project always sets one (an
            # OpenAI-compatible gateway is the normal local setup). Without it every
            # streamed answer reports zero tokens and costs $0 in the ledger.
            stream_usage=True,
        )
    if llm.provider == "ollama":
        return ChatOllama(
            base_url=llm.base_url,
            model=llm.model,
            temperature=llm.temperature,
            # Ollama's name for the completion cap. It reports usage on every
            # stream without being asked, so there is no stream_usage twin here.
            num_predict=llm.max_tokens,
        )
    # "gemini" is in the settings Literal and has no branch: langchain-google-genai
    # is not a dependency. Failing here names that, instead of booting an API whose
    # every answer 500s on the first token.
    raise ValueError(
        f"Unsupported LLM provider: {llm.provider} "
        "(no chat model is wired for it in services/llm/factory.py)"
    )
