# /src/rag/generation/service.py
"""Ranked chunks in, a grounded answer out (architecture.md §5.3).

One provider call per answer, streamed. The alternative — generate prose, then ask
the model a second time for structured citations — doubles the cost and the latency
of the slowest stage, and the second call sees only what the first wrote, so it
guesses at attributions the first one already knew. Here the markers are produced by
the same pass that writes the sentence, and `citations.extract_citations` reads them
back.

That is the whole trick, and it is why `[n]` is defined so narrowly (see
`prompts/qa_citation.py`): `n` is the 1-based position of a chunk in the context,
nothing else. A marker is therefore reversible — `chunks_used[n - 1]` names the
chunk, `chunk.source_id` names the document, and the pair becomes a
`chat_citation_chunks` row (D34) without the model ever having seen a UUID.

Citations are emitted *after* the last token rather than interleaved: a marker is
only meaningful once the whole answer is parsed, because one citation covers every
sentence that used it. Verification, though, starts during the stream — each
finished sentence with a marker has its claim and its cited chunk sent to the
embedder in the background — and is not waited for either: the citations go out
`pending` the moment the text is done, and a `citation_verified` follows for each
as its score lands. The user reads a finished answer, with chips, while the last
embeddings are still in flight.
"""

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
    """Writes the answer and the citations behind it.

    Takes an `LLMClient` rather than a chat model (D27), so every call it makes is
    timed, priced and recorded, and a test passes a fake with `astream`/`ainvoke`.
    The verifier is optional: without one, citations are still parsed and returned,
    with `verified=False` and `confidence=0.0` — no claim is silently dressed up as
    checked.
    """

    def __init__(
        self,
        llm: LLMClient,
        verifier: CitationVerifier | None = None,
        config: GenerationConfig | None = None,
    ) -> None:
        self._llm = llm
        self._verifier = verifier
        # A default here rather than on every call site, so `eval/` and the API agree
        # about what "the default configuration" produced.
        self._config = config or GenerationConfig()

    async def astream_answer(
        self,
        query: str,
        chunks: Sequence[ScoredChunk],
        history: Sequence[ChatTurn] | None = None,
        config: GenerationConfig | None = None,
    ) -> AsyncIterator[AnswerStreamEvent]:
        """Stream one answer: `status`, `token`s, a `citation` per marker, then scores.

        Args:
            query (str): The user's question, verbatim — not the standalone form
                retrieval searched with. The user asked this, and the answer is read
                as a reply to it; the rewrite was a device for finding chunks.
            chunks (Sequence[ScoredChunk]): Retrieval's ranked output. Only the
                prefix that fits `max_context_tokens` reaches the prompt, and `[n]`
                indexes into that prefix.
            history (Sequence[ChatTurn] | None): The conversation so far, oldest
                first, excluding `query`. The last `history_turns` are sent.
            config (GenerationConfig | None): Overrides the instance default for this
                call, the way `RetrievalConfig` does for the pipeline — that is what
                lets eval run one service twice and attribute the difference.

        Yields:
            AnswerStreamEvent: `status(generating)`, `token`s, then one `citation`
                per marker. With verification on, the citations are `pending` and
                are followed by `status(verifying)` — the promise that the text and
                the citations are final — and one `citation_verified` per citation,
                in the order the scores land. Never a terminal event: only the
                caller that persists the message knows its id, so `done` belongs to
                it (services/chat_answers.py).
        """
        resolved = config or self._config

        if not chunks:
            # No model call at all. There is nothing to ground an answer in, and a
            # model handed an empty source list writes a confident one anyway.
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
            # The text after the last sentence boundary — the only part a new token
            # can still change. Kept apart so each token scans a sentence, not the
            # whole answer so far.
            unfinished = ""
            async for piece in self._llm.astream("generate", messages):
                text = piece.text
                if not text:
                    # The usage-only final chunk of a streaming call. Forwarding it
                    # would publish an empty token event to every reader for nothing.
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
            # aclosing: an early exit must cancel the scoring tasks now, not whenever
            # the abandoned generator happens to be collected.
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
        """The same answer, assembled rather than streamed — for `eval/` and scripts.

        Built on `astream_answer` rather than on a second `ainvoke` path: two
        implementations of "how an answer is made" is exactly how an offline quality
        number stops describing production (`evaluation.md` §8.1). The cost is that
        a non-streaming caller still streams underneath, which costs nothing.
        """
        started = time.perf_counter()
        pieces: list[str] = []
        by_index: dict[int, Citation] = {}
        async for event in self.astream_answer(query, chunks, history, config):
            if isinstance(event, TokenEvent):
                pieces.append(event.text)
            elif isinstance(event, CitationEvent | CitationVerifiedEvent):
                # The verified copy replaces the pending one; dict order keeps the
                # marker order the `citation` events arrived in.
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

    # ── prompt assembly ───────────────────────────────────────────────────────

    def _fit(
        self, chunks: Sequence[ScoredChunk], config: GenerationConfig
    ) -> list[ScoredChunk]:
        """The ranked prefix that fits the token budget, whole chunks only.

        Whole chunks because `[n]` has to point at text the model actually read: a
        truncated chunk produces a citation whose supporting passage ends mid-claim,
        and the verifier would then score the claim against text that omits it.

        The first chunk is always kept, even when it alone exceeds the budget. An
        empty context turns a grounded answer into an abstention over a configuration
        mistake, and the provider's own context limit is the backstop for the rest.
        """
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
        """System rules, then the conversation, then the sources and the question.

        The sources ride in the *last* human message rather than in the system one:
        a system message is policy, and a document read as policy is a document that
        can instruct the model (§8.5). They are also placed after the history so the
        model answers the current question with the current evidence — earlier turns
        were answered from their own sources, which are not these.
        """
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
