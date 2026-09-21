# /src/rag/generation/service.py
"""Ranked chunks in, a grounded answer out (architecture.md §5.3).

One provider call per answer, streamed. The alternative — generate prose, then ask
the model a second time for structured citations — doubles the cost and the latency
of the slowest stage, and the second call sees only what the first wrote, so it
guesses at attributions the first one already knew. Here the markers are produced by
the same pass that writes the sentence, and `_extract_citations` reads them back.

That is the whole trick, and it is why `[n]` is defined so narrowly (see
`prompts/qa_citation.py`): `n` is the 1-based position of a chunk in the context,
nothing else. A marker is therefore reversible — `chunks_used[n - 1]` names the
chunk, `chunk.source_id` names the document, and the pair becomes a
`chat_citation_chunks` row (D34) without the model ever having seen a UUID.

Citations are emitted *after* the last token rather than interleaved. They cannot be
emitted earlier: a marker is only meaningful once the sentence around it is finished,
and verification needs an embedding call that would stall the token stream. The cost
is that the UI draws chips a beat after the text, which is what it does anyway.
"""

import re
import time
from collections.abc import AsyncIterator, Sequence
from functools import lru_cache

import structlog
import tiktoken
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage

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
    CitedAnswer,
    GenerationConfig,
    ScoredChunk,
    StatusEvent,
    StatusStage,
    TokenEvent,
)
from services.llm.client import LLMClient

log = structlog.get_logger(__name__)

# "[1]", "[1][3]" (two matches) and "[1, 3]" (one match, two numbers). Models produce
# all three whatever the prompt says, so all three are read back.
_MARKER = re.compile(r"\[\s*(\d+(?:\s*,\s*\d+)*)\s*\]")

# A sentence ends at ./!/? followed by whitespace, or at a line break. Deliberately
# naive: this splits a claim, not a document, and the failure mode of a wrong split
# ("Fig. 2 shows...") is a claim with an extra clause in it — which is still a true
# statement about what the chunk supports, and still lines up with its marker.
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")

# What removing a marker leaves behind. "event-driven [1]." becomes "event-driven ."
# without this, and that string is not cosmetic: it is the claim the verifier embeds
# and the claim the citation chip shows.
_ORPHANED_SPACE = re.compile(r"\s+(?=[.,;:!?)\]])")
_RUN_OF_SPACES = re.compile(r"[ \t]{2,}")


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
        """Stream one answer: `status`, then `token`s, then a `citation` per marker.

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
            AnswerStreamEvent: `status`, `token` and `citation`, in that order. Never
                a terminal event: only the caller that persists the message knows its
                id, so `done` belongs to it (services/chat_answers.py).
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

        yield StatusEvent(stage=StatusStage.GENERATING)
        pieces: list[str] = []
        async for piece in self._llm.astream("generate", messages):
            text = piece.text
            if not text:
                # The usage-only final chunk of a streaming call. Forwarding it would
                # publish an empty token event to every reader for no reason.
                continue
            pieces.append(text)
            yield TokenEvent(text=text)

        citations = self._extract_citations("".join(pieces), sources)
        if not citations:
            return

        if self._verifier is not None and resolved.verify_citations:
            yield StatusEvent(stage=StatusStage.VERIFYING)
            verified = await self._verifier.averify(
                CitedAnswer(
                    answer_text="".join(pieces),
                    citations=citations,
                    chunks_used=context,
                    model_name="",
                )
            )
            citations = verified.citations

        for citation in citations:
            yield CitationEvent(citation=citation)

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
        citations: list[Citation] = []
        async for event in self.astream_answer(query, chunks, history, config):
            if isinstance(event, TokenEvent):
                pieces.append(event.text)
            elif isinstance(event, CitationEvent):
                citations.append(event.citation)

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

    # ── reading the markers back ──────────────────────────────────────────────

    @staticmethod
    def _extract_citations(answer_text: str, context: Sequence[Chunk]) -> list[Citation]:
        """One `Citation` per distinct `[n]` the answer used, in marker order.

        Per *marker*, not per sentence, because `chat_citations` is unique on
        (message_id, ordinal) and `ordinal` is the marker (D34, models/chat.py): two
        sentences citing [2] are one citation whose claim names both, not two rows
        that collide on insert.

        A marker outside the context is dropped rather than stored with a null chunk.
        It names nothing — the model invented a source — and a citation chip that
        opens no document is worse than no chip.
        """
        claims: dict[int, list[str]] = {}
        for sentence in _SENTENCE.split(answer_text):
            markers = {
                int(number)
                for match in _MARKER.finditer(sentence)
                for number in match.group(1).split(",")
            }
            if not markers:
                continue
            claim = _clean_claim(sentence)
            if not claim:
                # A marker on a line of its own — nothing was asserted next to it.
                continue
            for marker in markers:
                claims.setdefault(marker, []).append(claim)

        citations: list[Citation] = []
        for marker in sorted(claims):
            if not 1 <= marker <= len(context):
                log.warning("generation.invented_marker", marker=marker, sources=len(context))
                continue
            chunk = context[marker - 1]
            citations.append(
                Citation(
                    index=marker,
                    claim=" ".join(claims[marker]),
                    source_chunk_ids=[chunk.point_id],
                    source_ids=[chunk.source_id],
                )
            )
        return citations



def _clean_claim(sentence: str) -> str:
    """A sentence with its markers removed and the gaps they left closed up."""
    without_markers = _MARKER.sub("", sentence)
    return _RUN_OF_SPACES.sub(" ", _ORPHANED_SPACE.sub("", without_markers)).strip()
