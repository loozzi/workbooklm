# /src/services/llm/usage.py

from typing import Protocol

from services.llm.schemas import LLMUsage


class UsageSink(Protocol):
    def record(self, usage: LLMUsage) -> None:
        """Record the usage of an LLM request."""
        ...

class ListUsageSink(UsageSink):
    def __init__(self):
        self.usages: list[LLMUsage] = []

    def record(self, usage: LLMUsage) -> None:
        """Record the usage of an LLM request."""
        self.usages.append(usage)

    