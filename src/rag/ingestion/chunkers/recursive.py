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

# A piece of the document with its place in `LoadedDocument.canonical()`: `text`,
# `start`, `end`, where `canonical.text[start:end] == text` holds exactly. Offsets are
# recorded while splitting and carried with the text from then on — never recovered
# afterwards with `canonical.find(chunk.text)`, which fails silently twice over: a
# re-joined chunk is no longer a substring, and repeated text (a running page header,
# a repeated table header) matches the first occurrence instead of the right one.
Span = tuple[str, int, int]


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
                char_start=start,
                char_end=end,
            )
            for index, (text, start, end, block) in enumerate(kept)
        ]

    # ------------------------------------------------------------------
    # Steps
    # ------------------------------------------------------------------

    def _pieces(
        self,
        document: LoadedDocument,
        config: ChunkConfig,
        encoding: tiktoken.Encoding,
    ) -> list[tuple[Span, int, ContentBlock]]:
        """Every block, split down to parts that fit, each still knowing its block.

        The block travels with its text rather than being looked up again later: it
        is what `section_path` and `page_number` come from, and re-deriving which
        block a window started in from character offsets is exactly the kind of
        bookkeeping that goes wrong silently.
        """
        canonical = document.canonical()
        pieces: list[tuple[Span, int, ContentBlock]] = []
        for block, start in zip(document.blocks, canonical.block_starts, strict=True):
            for span in _split(block.text, config.chunk_size, encoding, start):
                pieces.append((span, len(encoding.encode(span[0])), block))
        return pieces

    def _windows(
        self,
        pieces: list[tuple[Span, int, ContentBlock]],
        config: ChunkConfig,
        encoding: tiktoken.Encoding,
    ) -> list[tuple[str, int, int, ContentBlock]]:
        """Greedily fill windows, seeding each with the previous one's tail.

        The carry is a list of spans, not a string: a tail that reaches back across
        a JOIN is two pieces of source with a gap between them, and only keeping
        them as spans lets the next window's `char_start` point at the right place.
        """
        windows: list[tuple[str, int, int, ContentBlock]] = []
        buffer: list[Span] = []
        anchor: ContentBlock | None = None
        used = 0
        carry: list[Span] = []

        for span, tokens, block in pieces:
            if buffer and used + tokens > config.chunk_size:
                # anchor is set whenever buffer is non-empty; the assert is for the
                # type checker's benefit, not a runtime concern.
                assert anchor is not None
                parts = [*carry, *buffer]
                windows.append((*_assemble(parts), anchor))

                carry = _tail(parts, config.chunk_overlap, encoding)
                buffer, anchor, used = [], None, len(encoding.encode(_join(carry)))

            if anchor is None:
                anchor = block
            buffer.append(span)
            used += tokens

        if buffer:
            assert anchor is not None
            windows.append((*_assemble([*carry, *buffer]), anchor))

        return windows

    def _drop_runts(
        self,
        windows: list[tuple[str, int, int, ContentBlock]],
        config: ChunkConfig,
        encoding: tiktoken.Encoding,
    ) -> list[tuple[str, int, int, ContentBlock]]:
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


def _split(text: str, limit: int, encoding: tiktoken.Encoding, offset: int = 0) -> list[Span]:
    """`text` as parts of at most `limit` tokens, cutting at the widest boundary.

    Recursion is the whole point: a paragraph that is still too long is offered to
    the sentence splitter, and a single sentence longer than the window — a minified
    line, a base64 blob, a language this regex has no periods to find — falls through
    to a raw token slice. Each level only runs on what the level above could not
    make fit.

    `offset` is where `text` starts in the canonical text; every returned span is
    positioned in that same coordinate system, and its text is an exact slice of it.
    """
    spans = _strip(text, offset)
    if not spans:
        return []
    (stripped, start, _end) = spans[0]
    if len(encoding.encode(stripped)) <= limit:
        return spans

    for separator in (PARAGRAPH_RE, SENTENCE_RE):
        segments = _segments(stripped, separator)
        if sum(1 for segment, _ in segments if segment.strip()) > 1:
            return [
                piece
                for segment, at in segments
                for piece in _split(segment, limit, encoding, start + at)
            ]

    return _hard_split(stripped, limit, encoding, start)


def _segments(text: str, separator: re.Pattern[str]) -> list[tuple[str, int]]:
    """`separator.split(text)`, but each part keeps where it started."""
    segments: list[tuple[str, int]] = []
    cursor = 0
    for match in separator.finditer(text):
        segments.append((text[cursor : match.start()], cursor))
        cursor = match.end()
    segments.append((text[cursor:], cursor))
    return segments


def _hard_split(text: str, limit: int, encoding: tiktoken.Encoding, offset: int = 0) -> list[Span]:
    """Cut mid-sentence, by token count. The last resort, never the first choice.

    Cut in the *text* at the character where each token slice begins
    (`decode_with_offsets`), not by decoding the slices: a slice that starts inside
    a multi-byte character decodes to a replacement glyph that is in no source and
    shifts every offset after it. Slicing the string keeps each part an exact piece
    of the document — at worst one character moves to the neighbouring part.
    """
    tokens = encoding.encode(text)
    _, starts = encoding.decode_with_offsets(tokens)
    bounds = [starts[index] for index in range(0, len(tokens), limit)] + [len(text)]
    return [
        span
        for cut, next_cut in zip(bounds, bounds[1:], strict=False)
        for span in _strip(text[cut:next_cut], offset + cut)
    ]


def _strip(text: str, offset: int) -> list[Span]:
    """`text.strip()` as a span, or nothing if only whitespace is left."""
    stripped = text.strip()
    if not stripped:
        return []
    start = offset + len(text) - len(text.lstrip())
    return [(stripped, start, start + len(stripped))]


def _join(parts: list[Span]) -> str:
    return JOIN.join(text for text, _, _ in parts)


def _assemble(parts: list[Span]) -> tuple[str, int, int]:
    """A window's text and the canonical range it covers.

    The range runs from the first part's start to the last part's end: parts are in
    document order and adjacent, so what lies between them (a separator, whitespace
    the splitter dropped) is source the chunk spans, not a gap in it.
    """
    return _join(parts), parts[0][1], parts[-1][2]


def _tail(parts: list[Span], overlap: int, encoding: tiktoken.Encoding) -> list[Span]:
    """The last `overlap` tokens of a window, as the spans that open the next one.

    Measured on the window as emitted, so the overlap is exactly what the previous
    chunk ends with — including its own carried tail when the window held a single
    long piece — and then mapped back onto `parts`, so a tail that crosses a JOIN
    comes back as two spans with their own offsets instead of one string with none.
    """
    if overlap <= 0:
        return []
    text = _join(parts)
    tokens = encoding.encode(text)
    if len(tokens) <= overlap:
        position = 0
    else:
        _, starts = encoding.decode_with_offsets(tokens)
        position = starts[-overlap]

    tail: list[Span] = []
    cursor = 0
    for part_text, start, _end in parts:
        end = cursor + len(part_text)
        if end > position:
            cut = max(0, position - cursor)
            tail.extend(_strip(part_text[cut:], start + cut))
        cursor = end + len(JOIN)
    return tail
