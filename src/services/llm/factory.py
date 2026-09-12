# /src/services/llm/factory.py

from time import perf_counter

from langchain_core.schema import BaseMessage

from config import Settings
from services.llm.client import get_llm


class LLMClient:
    """A factory for creating LLM clients based on the configured provider."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._client = None

    def _get_client(self):
        """Return a langchain LLM instance for the configured provider."""
        if self._client is None:
            self._client = get_llm(self.settings)
        return self._client

    async def ainvoke(self, operation: str, messages: list[BaseMessage], **kwargs):
        """Invoke the LLM with the given operation and messages."""
        client = self._get_client()
        t0 = perf_counter()
        try:
            response = await client.ainvoke(messages, **kwargs)
        except Exception as e:
            print(f"Error occurred while invoking LLM: {e}")
            raise e
        self._emit(operation, response.usage_metadata, t0=t0)
        return response

    def invoke(self, operation: dict, messages: list[BaseMessage], **kwargs):
        """Invoke the LLM with the given operation and messages."""
        client = self._get_client()
        t0 = perf_counter()
        try:
            response = client.invoke(messages, **kwargs)
        except Exception as e:
            print(f"Error occurred while invoking LLM: {e}")
            raise e
        self._emit(operation, response.usage_metadata, t0=t0)
        return response

    def _emit(self, operation: dict, usage: dict, t0: float):
        """Emit usage metrics for the LLM request."""
        latency_ms = int((perf_counter() - t0) * 1000)
        usage["latency_ms"] = latency_ms
        # TODO: Here you would typically log or send the usage metrics to a monitoring system
        print(f"LLM Usage: {usage}")

    