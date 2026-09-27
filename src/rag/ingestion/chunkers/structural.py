# /src/rag/ingestion/chunkers/structural.py

from dataclasses import dataclass, field
from typing import Literal

import tiktoken

from rag.ingestion.chunkers.base import ChunkerProtocol, rooted_section_path
from rag.ingestion.chunkers.recursive import (
    JOIN,
    Span,
    _assemble,
    _encoding,
    _join,
    _split,
    _strip,
    _tail,
)
from rag.ingestion.chunkers.table import split_table
from rag.schemas import BlockType, Chunk, ChunkConfig, ChunkerError, ContentBlock, LoadedDocument


@dataclass
class Section:
    """A heading plus every block after it until the next heading of any level."""

    path: list[str]
    level: int
    blocks: list[ContentBlock] = field(default_factory=list)

    @property
    def parent(self) -> list[str]:
        return self.path[:-1]


def group_sections(blocks: list[ContentBlock]) -> list[Section]:
    """Split a document's blocks into sections, in order. Pure: no tokenizer involved."""
    sections: list[Section] = []
    for block in blocks:
        if block.block_type is BlockType.HEADING:
            sections.append(
                Section(
                    path=list(block.section_path),
                    level=block.heading_level or len(block.section_path),
                    blocks=[block],
                )
            )
        elif not sections:
            sections.append(Section(path=list(block.section_path), level=0, blocks=[block]))
        else:
            sections[-1].blocks.append(block)
    return sections


class StructuralChunker(ChunkerProtocol):
    """Implements ChunkerProtocol for pdf and web (source-aware-chunking.md §1)."""

    def __init__(self, source_type: Literal["pdf", "web", "text"]) -> None:
        self._source_type = source_type

    def chunk(self, document: LoadedDocument, config: ChunkConfig) -> list[Chunk]:
        """Group blocks into sections, then pack each section to the token budget."""
        encoding = _encoding(config.tokenizer)

        if config.chunk_overlap >= config.chunk_size:
            raise ChunkerError(
                f"chunk_overlap ({config.chunk_overlap}) must be smaller than "
                f"chunk_size ({config.chunk_size})"
            )

        canonical = document.canonical()
        starts = {
            id(block): start
            for block, start in zip(document.blocks, canonical.block_starts, strict=True)
        }

        pieces: list[tuple[str, int, int, list[str], int | None]] = []
        group: list[Section] = []
        group_tokens = 0

        for section in group_sections(document.blocks):
            text = _section_text(section)
            if not text:
                continue
            tokens = len(encoding.encode(text))

            if tokens > config.chunk_size or _has_table(section):
                absorbed: int | None = None
                if group and _is_caption_of(group, section):
                    absorbed = _group_span(group, starts)[1]
                elif group:
                    pieces.append(_emit_group(group, starts))
                group, group_tokens = [], 0
                windows = _section_windows(section, config, encoding, starts)
                if absorbed is not None and windows:
                    text, _start, end, page = windows[0]
                    windows[0] = (text, absorbed, end, page)
                pieces.extend(
                    (text, start, end, section.path, page) for text, start, end, page in windows
                )
                continue

            if group and _can_merge(group, group_tokens, section, tokens, config):
                group.append(section)
                group_tokens += tokens
                continue

            if group:
                pieces.append(_emit_group(group, starts))
            group, group_tokens = [section], tokens

        if group:
            pieces.append(_emit_group(group, starts))

        if document.blocks and not pieces:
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
                section_path=rooted_section_path(path, self._source_type, document.title),
                page_number=page,
                url=document.url,
                char_start=start,
                char_end=end,
            )
            for index, (text, start, end, path, page) in enumerate(pieces)
        ]


def _can_merge(
    group: list[Section],
    group_tokens: int,
    section: Section,
    tokens: int,
    config: ChunkConfig,
) -> bool:
    """Whether `section` may join the pending group of small sections."""
    if group_tokens + tokens > config.chunk_size:
        return False
    if group_tokens >= config.min_chunk_size and tokens >= config.min_chunk_size:
        return False
    last = group[-1]
    return section.parent in (last.parent, last.path)


Window = tuple[str, int, int, int | None]


def _emit_group(
    group: list[Section], starts: dict[int, int]
) -> tuple[str, int, int, list[str], int | None]:
    """One chunk from a run of merged sections, attributed to their common parent."""
    text, start, end = _group_span(group, starts)
    return text, start, end, _common_prefix([section.path for section in group]), _first_page(group)


def _group_span(group: list[Section], starts: dict[int, int]) -> tuple[str, int, int]:
    return _assemble(_block_spans([b for section in group for b in section.blocks], starts))


def _common_prefix(paths: list[list[str]]) -> list[str]:
    prefix = paths[0]
    for path in paths[1:]:
        length = 0
        while length < min(len(prefix), len(path)) and prefix[length] == path[length]:
            length += 1
        prefix = prefix[:length]
    return list(prefix)


def _first_page(group: list[Section]) -> int | None:
    return next(
        (
            block.page_number
            for section in group
            for block in section.blocks
            if block.page_number is not None
        ),
        None,
    )


def _section_text(section: Section) -> str:
    return _join(_block_spans(section.blocks, None))


def _block_spans(blocks: list[ContentBlock], starts: dict[int, int] | None) -> list[Span]:
    """Each non-blank block, stripped, positioned in the canonical text."""
    return [
        span
        for block in blocks
        for span in _strip(block.text, starts[id(block)] if starts is not None else 0)
    ]


def _is_caption_of(group: list[Section], section: Section) -> bool:
    """Whether the pending group is nothing but headings above a table section."""
    return _has_table(section) and all(
        len(member.blocks) == 1
        and member.blocks[0].block_type is BlockType.HEADING
        and section.path[: len(member.path)] == member.path
        for member in group
    )


def _has_table(section: Section) -> bool:
    return any(block.block_type is BlockType.TABLE for block in section.blocks)


def _section_windows(
    section: Section,
    config: ChunkConfig,
    encoding: tiktoken.Encoding,
    starts: dict[int, int],
) -> list[Window]:
    """The section as runs of prose separated by its tables, each run chunked alone."""
    windows: list[Window] = []
    prose: list[ContentBlock] = []

    for block in section.blocks:
        if block.block_type is not BlockType.TABLE:
            prose.append(block)
            continue
        lead: int | None = None
        if len(prose) == 1 and prose[0].block_type is BlockType.HEADING:
            heading = _block_spans(prose, starts)
            lead = heading[0][1] if heading else None
            prose = []
        windows.extend(_prose_windows(prose, config, encoding, starts))
        windows.extend(_table_windows(block, section.path, config, encoding, starts, lead))
        prose = []

    windows.extend(_prose_windows(prose, config, encoding, starts))
    return windows


def _prose_windows(
    blocks: list[ContentBlock],
    config: ChunkConfig,
    encoding: tiktoken.Encoding,
    starts: dict[int, int],
) -> list[Window]:
    """One chunk if the run fits, otherwise overlapping windows inside the run."""
    spans = _block_spans(blocks, starts)
    if not spans:
        return []
    text, start, end = _assemble(spans)
    if len(encoding.encode(text)) <= config.chunk_size:
        return [(text, start, end, blocks[0].page_number)]
    return _split_blocks(blocks, config, encoding, starts)


def _table_windows(
    block: ContentBlock,
    path: list[str],
    config: ChunkConfig,
    encoding: tiktoken.Encoding,
    starts: dict[int, int],
    lead: int | None = None,
) -> list[Window]:
    """The table, whole or cut by row, each piece prefixed with its caption."""
    caption = " > ".join(path)
    reserved = len(encoding.encode(caption)) + len(encoding.encode(JOIN)) if caption else 0
    base = starts[id(block)]
    windows: list[Window] = [
        (
            f"{caption}{JOIN}{piece.text}" if caption else piece.text,
            base + piece.start,
            base + piece.end,
            block.page_number,
        )
        for piece in split_table(block.text, config.chunk_size - reserved, encoding)
    ]
    if lead is not None and windows:
        text, _start, end, page = windows[0]
        windows[0] = (text, lead, end, page)
    return windows


def _split_blocks(
    blocks: list[ContentBlock],
    config: ChunkConfig,
    encoding: tiktoken.Encoding,
    starts: dict[int, int],
) -> list[Window]:
    """Greedy windows over a run of prose blocks, overlapping only with each other."""
    windows: list[Window] = []
    buffer: list[Span] = []
    page: int | None = None
    used = 0
    carry: list[Span] = []
    join_cost = len(encoding.encode(JOIN))
    limit = config.chunk_size - config.chunk_overlap - join_cost

    for block in blocks:
        for span in _split(block.text, limit, encoding, starts[id(block)]):
            tokens = len(encoding.encode(span[0]))
            cost = tokens + (join_cost if buffer or carry else 0)
            if buffer and used + cost > config.chunk_size:
                parts = [*carry, *buffer]
                windows.append((*_assemble(parts), page))
                carry = _tail(parts, config.chunk_overlap, encoding)
                buffer, page, used = [], None, len(encoding.encode(_join(carry)))
                cost = tokens + (join_cost if carry else 0)

            if not buffer:
                page = block.page_number
            buffer.append(span)
            used += cost

    if buffer:
        windows.append((*_assemble([*carry, *buffer]), page))

    return windows
