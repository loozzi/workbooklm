# /src/rag/generation/service.py

import time
from collections.abc import AsyncIterator, Sequence
from contextlib import aclosing
from functools import lru_cache

import structlog
import tiktoken
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage

from rag.generation.citations import (
    claims_by_marker,
    extract_citations,
    prefetch_finished,
    scores_as_they_land,
)
from rag.generation.prompts.qa_citation import (
    NO_CONTEXT_ANSWER,
    QA_USER_TEMPLATE,
    format_context,
)
from rag.generation.prompts.qa_system import QA_SYSTEM_PROMPT
from rag.generation.verifier import CitationVerifier
from rag.schemas import (
    AnswerStreamEvent,
    ChatTurn,
    Chunk,
    Citation,
    CitationEvent,
    CitationVerifiedEvent,
    CitedAnswer,
    GenerationConfig,
    ScoredChunk,
    StatusEvent,
    StatusStage,
    TokenEvent,
)
from services.llm.client import LLMClient

log = structlog.get_logger(__name__)

@lru_cache(maxsize=4)
def _encoding(name: str) -> tiktoken.Encoding:
    """Built once per tokenizer name: `get_encoding` reads the BPE ranks from disk."""
    return tiktoken.get_encoding(name)


class GenerationService:
    """Writes the answer and the citations behind it."""

    def __init__(
        self,
        llm: LLMClient,
        verifier: CitationVerifier | None = None,
        config: GenerationConfig | None = None,
    ) -> None:
        self._llm = llm
        self._verifier = verifier
        self._config = config or GenerationConfig()

    async def astream_answer(
        self,
        query: str,
        chunks: Sequence[ScoredChunk],
        history: Sequence[ChatTurn] | None = None,
        config: GenerationConfig | None = None,
    ) -> AsyncIterator[AnswerStreamEvent]:
        """Stream one answer: `status`, `token`s, a `citation` per marker, then scores."""
        resolved = config or self._config

        if not chunks:
            yield StatusEvent(stage=StatusStage.GENERATING)
            yield TokenEvent(text=NO_CONTEXT_ANSWER)
            return

        context = self._fit(chunks, resolved)
        sources = [scored.chunk for scored in context]
        messages = self._messages(query, sources, history, resolved)
        verification = (
            self._verifier.session(context)
            if self._verifier is not None and resolved.verify_citations
            else None
        )

        try:
            yield StatusEvent(stage=StatusStage.GENERATING)
            pieces: list[str] = []
            unfinished = ""
            async for piece in self._llm.astream("generate", messages):
                text = piece.text
                if not text:
                    continue
                pieces.append(text)
                yield TokenEvent(text=text)
                if verification is not None:
                    unfinished = prefetch_finished(verification, unfinished + text, sources)

            answer_text = "".join(pieces)
            claims = claims_by_marker(answer_text)
            citations = extract_citations(answer_text, sources, claims)
            if not citations:
                return

            if verification is None:
                for citation in citations:
                    yield CitationEvent(citation=citation)
                return

            for citation in citations:
                yield CitationEvent(citation=citation, pending=True)
            yield StatusEvent(stage=StatusStage.VERIFYING)
            async with aclosing(
                scores_as_they_land(verification, citations, claims, sources)
            ) as scores:
                async for verified in scores:
                    yield CitationVerifiedEvent(citation=verified)
        finally:
            if verification is not None:
                await verification.aclose()

    async def agenerate(
        self,
        query: str,
        chunks: Sequence[ScoredChunk],
        history: Sequence[ChatTurn] | None = None,
        config: GenerationConfig | None = None,
        model_name: str = "",
    ) -> CitedAnswer:
        """The same answer, assembled rather than streamed — for `eval/` and scripts."""
        started = time.perf_counter()
        pieces: list[str] = []
        by_index: dict[int, Citation] = {}
        async for event in self.astream_answer(query, chunks, history, config):
            if isinstance(event, TokenEvent):
                pieces.append(event.text)
            elif isinstance(event, CitationEvent | CitationVerifiedEvent):
                by_index[event.citation.index] = event.citation
        citations = list(by_index.values())

        resolved = config or self._config
        return CitedAnswer(
            answer_text="".join(pieces).strip(),
            citations=citations,
            chunks_used=self._fit(chunks, resolved) if chunks else [],
            model_name=model_name,
            generation_time_ms=int((time.perf_counter() - started) * 1000),
            abstained=not chunks,
        )

    def _fit(
        self, chunks: Sequence[ScoredChunk], config: GenerationConfig
    ) -> list[ScoredChunk]:
        """The ranked prefix that fits the token budget, whole chunks only."""
        encoding = _encoding(config.tokenizer)
        kept: list[ScoredChunk] = []
        remaining = config.max_context_tokens
        for scored in chunks:
            cost = len(encoding.encode(scored.chunk.text))
            if kept and cost > remaining:
                break
            kept.append(scored)
            remaining -= cost
        if len(kept) < len(chunks):
            log.info("generation.context_trimmed", kept=len(kept), retrieved=len(chunks))
        return kept

    def _messages(
        self,
        query: str,
        context: Sequence[Chunk],
        history: Sequence[ChatTurn] | None,
        config: GenerationConfig,
    ) -> list[BaseMessage]:
        """System rules, then the conversation, then the sources and the question."""
        messages: list[BaseMessage] = [SystemMessage(QA_SYSTEM_PROMPT)]
        for turn in (history or [])[-config.history_turns :]:
            messages.append(
                HumanMessage(turn.content)
                if turn.role == "user"
                else AIMessage(turn.content)
            )
        messages.append(
            HumanMessage(
                QA_USER_TEMPLATE.format(context=format_context(context), question=query)
            )
        )
        return messages
