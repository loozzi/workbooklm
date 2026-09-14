# /src/services/llm/usage.py
"""Where `LLMClient` hands usage records, without knowing a database exists (D14)."""

from typing import Protocol

from services.llm.schemas import LLMUsage


class UsageSink(Protocol):
    def record(self, usage: LLMUsage) -> None: ...


class ListUsageSink:
    """Default sink: accumulates in memory for the life of one request or job.

    The entry point creates one, passes it to the `LLMClient` it builds, and
    batch-inserts `records` once the request or job ends — one round trip however
    many calls the pipeline made. Safe to share between concurrent asyncio tasks:
    `append` never yields to the loop.
    """

    def __init__(self) -> None:
        self.records: list[LLMUsage] = []

    def record(self, usage: LLMUsage) -> None:
        self.records.append(usage)
