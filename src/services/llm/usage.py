# /src/services/llm/usage.py

from typing import Protocol

from services.llm.schemas import LLMUsage


class UsageSink(Protocol):
    def record(self, usage: LLMUsage) -> None: ...


class ListUsageSink:
    """Default sink: accumulates in memory for the life of one request or job."""

    def __init__(self) -> None:
        self.records: list[LLMUsage] = []

    def record(self, usage: LLMUsage) -> None:
        self.records.append(usage)
