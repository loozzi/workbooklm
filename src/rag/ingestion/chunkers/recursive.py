# /src/rag/ingestion/chunkers/recursive.py

import re
from functools import lru_cache
from typing import Literal

import tiktoken

from rag.ingestion.chunkers.base import ChunkerProtocol, rooted_section_path
from rag.schemas import Chunk, ChunkConfig, ChunkerError, ContentBlock, LoadedDocument

PARAGRAPH_RE = re.compile(r"\n\s*\n")
SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")

JOIN = "\n\n"

Span = tuple[str, int, int]


@lru_cache(maxsize=8)
def _encoding(name: str) -> tiktoken.Encoding:
    """The tokenizer named by `ChunkConfig.tokenizer`, built once per process."""
    try:
        return tiktoken.get_encoding(name)
    except Exception as exc:
        raise ChunkerError(f"Unknown tokenizer {name!r}: {exc}") from exc


class RecursiveChunker(ChunkerProtocol):
    """Implements ChunkerProtocol for every source type (architecture.md §5.1)."""

    def __init__(self, source_type: Literal["pdf", "web", "text"]) -> None:
        self._source_type = source_type

    def chunk(self, document: LoadedDocument, config: ChunkConfig) -> list[Chunk]:
        """Pack blocks into token-budgeted windows, overlapping by `chunk_overlap`."""
        encoding = _encoding(config.tokenizer)

        if config.chunk_overlap >= config.chunk_size:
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
                section_path=rooted_section_path(
                    block.section_path, self._source_type, document.title
                ),
                page_number=block.page_number,
                url=document.url,
                char_start=start,
                char_end=end,
            )
            for index, (text, start, end, block) in enumerate(kept)
        ]

    def _pieces(
        self,
        document: LoadedDocument,
        config: ChunkConfig,
        encoding: tiktoken.Encoding,
    ) -> list[tuple[Span, int, ContentBlock]]:
        """Every block, split down to parts that fit, each still knowing its block."""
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
        """Greedily fill windows, seeding each with the previous one's tail."""
        windows: list[tuple[str, int, int, ContentBlock]] = []
        buffer: list[Span] = []
        anchor: ContentBlock | None = None
        used = 0
        carry: list[Span] = []

        for span, tokens, block in pieces:
            if buffer and used + tokens > config.chunk_size:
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
        """Discard windows below `min_chunk_size` — unless that discards everything."""
        kept = [
            window
            for window in windows
            if len(encoding.encode(window[0])) >= config.min_chunk_size
        ]
        return kept or windows


def _split(text: str, limit: int, encoding: tiktoken.Encoding, offset: int = 0) -> list[Span]:
    """`text` as parts of at most `limit` tokens, cutting at the widest boundary."""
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
    """Cut mid-sentence, by token count. The last resort, never the first choice."""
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
    """A window's text and the canonical range it covers."""
    return _join(parts), parts[0][1], parts[-1][2]


def _tail(parts: list[Span], overlap: int, encoding: tiktoken.Encoding) -> list[Span]:
    """The last `overlap` tokens of a window, as the spans that open the next one."""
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
