# /src/rag/ingestion/chunkers/recursive.py
"""Fixed-size, overlapping chunks that cut at the largest boundary that still fits.

This is the deliberately dumb baseline (`docs/guides/baseline-fixed-size-chunker.md`)
that `StructuralChunker` and `TableChunker` have to beat later, on a number rather
than on an argument. It is "recursive" in the one sense that costs nothing: an
oversized block is split by paragraph, then by sentence, and only then mid-sentence
by raw token count — the first boundary that fits wins, so a hard cut through the
middle of a sentence happens only where the text offers nothing better.

**Tokens, not characters.** `chunk_size` and `chunk_overlap` are counted with
tiktoken's `cl100k_base` (`ChunkConfig.tokenizer`), the unit the embedding model
actually consumes and the unit its context limit is expressed in. A character-based
baseline needs no dependency and is arguably more honestly dumb, but it would make
the M3 comparison "retrieval quality per character", a number that describes nothing
an embedder charges for. tiktoken is already installed (it arrives with
langchain-openai) so this costs a direct dependency declaration, not a new package.

What is deliberately NOT here: semantic boundary detection, table-awareness beyond
keeping a table block whole when it fits, heading-aware section merging. Each is a
heuristic about content, and each belongs to the chunker written to be measured
against this one.
"""

import re
from functools import lru_cache
from typing import Literal

import tiktoken

from rag.ingestion.chunkers.base import ChunkerProtocol, rooted_section_path
from rag.schemas import Chunk, ChunkConfig, ChunkerError, ContentBlock, LoadedDocument

# The two boundaries worth trying before cutting by token count. Paragraph first
# because a blank line is an author's own boundary; sentence second because a period
# followed by whitespace is the widest agreement about "a complete thought" that a
# regex can reach without a language model.
PARAGRAPH_RE = re.compile(r"\n\s*\n")
SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")

# What joins two pieces inside one chunk. A blank line, so the reassembled text reads
# the way the document did and a pipe table keeps its own line structure. It costs one
# token per join, which the fit test below ignores — a rounding error against a
# 512-token window, and always in the safe direction only by one token per boundary.
JOIN = "\n\n"


@lru_cache(maxsize=8)
def _encoding(name: str) -> tiktoken.Encoding:
    """The tokenizer named by `ChunkConfig.tokenizer`, built once per process.

    Cached because `get_encoding` reads (and on a cold cache downloads) the BPE
    ranks: doing that per document would put a file read in the middle of every
    ingest. Small maxsize — the number of distinct tokenizers in play is one.
    """
    try:
        return tiktoken.get_encoding(name)
    except Exception as exc:
        # A typo in an operator's `WORKBOOKLM_INGESTION__TOKENIZER` must not reach the
        # generic `except Exception` in the worker, which would retry it three times
        # for a name that will never resolve.
        raise ChunkerError(f"Unknown tokenizer {name!r}: {exc}") from exc


class RecursiveChunker(ChunkerProtocol):
    """Implements ChunkerProtocol for every source type (architecture.md §5.1).

    `source_type` is a constructor argument rather than something read off the
    document, because `LoadedDocument` genuinely does not carry it: a loader is told
    what it is opening (`SourceMetadata`) and returns what it found, and the two are
    not the same fact. `IngestionService._select_chunker` — which already receives
    the source type to decide *which* chunker to build — passes it through.
    """

    def __init__(self, source_type: Literal["pdf", "web", "text"]) -> None:
        self._source_type = source_type

    def chunk(self, document: LoadedDocument, config: ChunkConfig) -> list[Chunk]:
        """Pack blocks into token-budgeted windows, overlapping by `chunk_overlap`.

        Raises:
            ChunkerError: the tokenizer name is unknown, the overlap does not leave
                room for progress, or a document with blocks produced no chunk at
                all — the last of which would otherwise mark a source `processed`
                with nothing retrievable in it.
        """
        encoding = _encoding(config.tokenizer)

        if config.chunk_overlap >= config.chunk_size:
            # Every window would start already full of the previous window's tail and
            # the walk would never advance — a config mistake, caught here rather than
            # as a worker that runs until its job timeout.
            raise ChunkerError(
                f"chunk_overlap ({config.chunk_overlap}) must be smaller than "
                f"chunk_size ({config.chunk_size})"
            )

        pieces = self._pieces(document, config, encoding)
        windows = self._windows(pieces, config, encoding)
        kept = self._drop_runts(windows, config, encoding)

        if document.blocks and not kept:
            raise ChunkerError(
                f"document {document.source_id} has {len(document.blocks)} blocks "
                "but produced no chunk"
            )

        return [
            Chunk(
                source_id=document.source_id,
                source_type=self._source_type,
                chunk_index=index,
                text=text,
                # From the block the window STARTS in. A fixed-size window can span a
                # heading boundary, and attributing it to where it begins is the
                # cheap answer; improving it is what StructuralChunker is for, and
                # that only becomes worth doing once a number says it matters.
                # Rooted for pdf/web like StructuralChunker's, so the baseline passes
                # the same validate_chunk when eval forces it onto those sources.
                section_path=rooted_section_path(
                    block.section_path, self._source_type, document.title
                ),
                page_number=block.page_number,
                # Only meaningful for web, and None everywhere else because that is
                # what LoadedDocument.url holds for a pdf or a text file.
                url=document.url,
            )
            for index, (text, block) in enumerate(kept)
        ]

    # ------------------------------------------------------------------
    # Steps
    # ------------------------------------------------------------------

    def _pieces(
        self,
        document: LoadedDocument,
        config: ChunkConfig,
        encoding: tiktoken.Encoding,
    ) -> list[tuple[str, int, ContentBlock]]:
        """Every block, split down to parts that fit, each still knowing its block.

        The block travels with its text rather than being looked up again later: it
        is what `section_path` and `page_number` come from, and re-deriving which
        block a window started in from character offsets is exactly the kind of
        bookkeeping that goes wrong silently.
        """
        pieces: list[tuple[str, int, ContentBlock]] = []
        for block in document.blocks:
            for part in _split(block.text, config.chunk_size, encoding):
                pieces.append((part, len(encoding.encode(part)), block))
        return pieces

    def _windows(
        self,
        pieces: list[tuple[str, int, ContentBlock]],
        config: ChunkConfig,
        encoding: tiktoken.Encoding,
    ) -> list[tuple[str, ContentBlock]]:
        """Greedily fill windows, seeding each with the previous one's tail."""
        windows: list[tuple[str, ContentBlock]] = []
        buffer: list[str] = []
        anchor: ContentBlock | None = None
        used = 0
        carry = ""

        for text, tokens, block in pieces:
            if buffer and used + tokens > config.chunk_size:
                emitted = f"{carry}{JOIN}{JOIN.join(buffer)}" if carry else JOIN.join(buffer)
                # anchor is set whenever buffer is non-empty; the assert is for the
                # type checker's benefit, not a runtime concern.
                assert anchor is not None
                windows.append((emitted, anchor))

                carry = _tail(emitted, config.chunk_overlap, encoding)
                buffer, anchor, used = [], None, len(encoding.encode(carry))

            if anchor is None:
                anchor = block
            buffer.append(text)
            used += tokens

        if buffer:
            emitted = f"{carry}{JOIN}{JOIN.join(buffer)}" if carry else JOIN.join(buffer)
            assert anchor is not None
            windows.append((emitted, anchor))

        return windows

    def _drop_runts(
        self,
        windows: list[tuple[str, ContentBlock]],
        config: ChunkConfig,
        encoding: tiktoken.Encoding,
    ) -> list[tuple[str, ContentBlock]]:
        """Discard windows below `min_chunk_size` — unless that discards everything.

        Greedy packing fills every window to the brim except the last, so "a window
        under the threshold" means the tail: a few words left over after the final
        split, which embed into a point that matches everything weakly. That is the
        only content this can drop.

        The fallback is `windows`, not `windows[:1]`. Nothing surviving means one of
        two things — a whole document shorter than the threshold (a legitimate
        one-line note, and returning zero chunks would mark the source `processed`
        with nothing retrievable in it), or a `min_chunk_size` configured above
        `chunk_size`, where every window is short and keeping only the first would
        silently throw away most of the document.
        """
        kept = [
            window
            for window in windows
            if len(encoding.encode(window[0])) >= config.min_chunk_size
        ]
        return kept or windows


# ---------------------------------------------------------------------------
# Splitting
# ---------------------------------------------------------------------------


def _split(text: str, limit: int, encoding: tiktoken.Encoding) -> list[str]:
    """`text` as parts of at most `limit` tokens, cutting at the widest boundary.

    Recursion is the whole point: a paragraph that is still too long is offered to
    the sentence splitter, and a single sentence longer than the window — a minified
    line, a base64 blob, a language this regex has no periods to find — falls through
    to a raw token slice. Each level only runs on what the level above could not
    make fit.
    """
    text = text.strip()
    if not text:
        return []
    if len(encoding.encode(text)) <= limit:
        return [text]

    for separator in (PARAGRAPH_RE, SENTENCE_RE):
        parts = [part for part in (p.strip() for p in separator.split(text)) if part]
        if len(parts) > 1:
            return [piece for part in parts for piece in _split(part, limit, encoding)]

    return _hard_split(text, limit, encoding)


def _hard_split(text: str, limit: int, encoding: tiktoken.Encoding) -> list[str]:
    """Cut mid-sentence, by token count. The last resort, never the first choice."""
    tokens = encoding.encode(text)
    slices = (tokens[start : start + limit] for start in range(0, len(tokens), limit))
    # decode() replaces a token slice that lands mid-character rather than raising,
    # which is the right trade here: one mangled glyph at a cut point, not a failed
    # ingest of an otherwise readable document.
    return [part for part in (encoding.decode(s).strip() for s in slices) if part]


def _tail(text: str, overlap: int, encoding: tiktoken.Encoding) -> str:
    """The last `overlap` tokens of a window, which open the next one.

    Taken from the emitted text rather than from the pieces that built it, so the
    overlap is exactly what the previous chunk ends with — including its own carried
    tail when the window held a single long piece.
    """
    if overlap <= 0:
        return ""
    return encoding.decode(encoding.encode(text)[-overlap:]).strip()
