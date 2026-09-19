# /src/rag/ingestion/chunkers/structural.py
"""Chunks that follow the author's headings instead of a fixed token window.

One chunker for pdf AND web (`docs/guides/source-aware-chunking.md` §0): both go
through `markdown.to_blocks`, so both arrive as the same typed HEADING / PARAGRAPH /
TABLE blocks with `section_path` already filled in. The difference between them is
only `page_number` vs `url`, which is what the `source_type` argument carries — the
same answer `RecursiveChunker` gives.

The algorithm, per section in document order:

    fits the budget       → one chunk
    exceeds the budget    → split INSIDE the section at paragraph boundaries
                            (recursive.py's `_split` for an over-long paragraph)
    tiny                  → merge with the neighbouring sibling (same parent)
                            until the budget is full

Tables are atomic (§2): a TABLE block never shares a chunk with prose. One that fits
is its own chunk; an oversized one is cut by row in `table.split_table`, repeating
the header. Every table chunk opens with its `section_path` as a caption, since that
is the only caption the loader gives us — guessing which paragraph is the caption
would glue unrelated prose onto every table.

Four things this deliberately does differently from the baseline, because each is
the defect structural chunking exists to fix:

- **No overlap across a heading boundary.** Overlap is applied only between the
  windows of one oversized section; a new section always starts clean.
- **`section_path` is the section's, not the first block's.** A chunk never leaves
  its section (or, when merged, its siblings' common parent), so the path is exact.
- **A table is never cut in half.** The baseline slices a table wherever its window
  ends; here a table is cut only between rows, and every piece keeps its header.
- **Nothing is dropped for being short.** A one-line section ("Deadline: 5 March")
  is exactly what a factoid question targets; it is merged, never discarded.

What is NOT here yet: `char_start`/`char_end` (§6).
"""

from dataclasses import dataclass, field
from typing import Literal

import tiktoken

from rag.ingestion.chunkers.base import ChunkerProtocol, rooted_section_path
from rag.ingestion.chunkers.recursive import JOIN, _encoding, _split, _tail
from rag.ingestion.chunkers.table import split_table
from rag.schemas import BlockType, Chunk, ChunkConfig, ChunkerError, ContentBlock, LoadedDocument


@dataclass
class Section:
    """A heading plus every block after it until the next heading of any level.

    "Any level", not "same or higher": a parent's intro text and each of its
    subsections are separate sections here, and the sibling merge below is what
    puts a short intro back together with its first child. Nesting children inside
    the parent instead would make every H1 one giant oversized section that then
    has to be split without knowing where its subsections start.

    `level` is 0 for the preamble — the blocks before the first heading.
    """

    path: list[str]
    level: int
    blocks: list[ContentBlock] = field(default_factory=list)

    @property
    def parent(self) -> list[str]:
        return self.path[:-1]


def group_sections(blocks: list[ContentBlock]) -> list[Section]:
    """Split a document's blocks into sections, in order. Pure: no tokenizer involved.

    A section's path is its heading block's `section_path` (which includes the
    heading itself, see `markdown.to_blocks`). A section that opens without a
    heading — the preamble, or a PDF whose first page starts mid-section — takes
    the path of its first block.
    """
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
        """Group blocks into sections, then pack each section to the token budget.

        A chunk that spans several pages takes the page of its first block as its
        `page_number` — `validate_chunk` requires exactly one for a pdf, and the
        first is where a reader should start looking.

        Raises:
            ChunkerError: the tokenizer name is unknown, the overlap does not leave
                room for progress, or a document with blocks produced no chunk.
        """
        encoding = _encoding(config.tokenizer)

        if config.chunk_overlap >= config.chunk_size:
            raise ChunkerError(
                f"chunk_overlap ({config.chunk_overlap}) must be smaller than "
                f"chunk_size ({config.chunk_size})"
            )

        pieces: list[tuple[str, list[str], int | None]] = []
        group: list[Section] = []
        group_tokens = 0

        for section in group_sections(document.blocks):
            text = _section_text(section)
            if not text:
                continue
            tokens = len(encoding.encode(text))

            if tokens > config.chunk_size or _has_table(section):
                # Oversized, or holding a table: never merged with anything, chunked
                # on its own, and the pending group is flushed first so document
                # order is kept. A table section is excluded from merging even when
                # it is small, because a merge would put its table in one chunk with
                # a sibling's prose — the one thing a table chunk must not be.
                if group and not _is_caption_of(group, section):
                    pieces.append(_emit_group(group))
                group, group_tokens = [], 0
                pieces.extend(
                    (window, section.path, page)
                    for window, page in _section_windows(section, config, encoding)
                )
                continue

            if group and _can_merge(group, group_tokens, section, tokens, config):
                group.append(section)
                group_tokens += tokens
                continue

            if group:
                pieces.append(_emit_group(group))
            group, group_tokens = [section], tokens

        if group:
            pieces.append(_emit_group(group))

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
                # Rooted at emission, not in `group_sections`: a merge of two root
                # siblings has an empty common parent too, and rooting after the
                # merge covers that case and the preamble with one rule.
                section_path=rooted_section_path(path, self._source_type, document.title),
                page_number=page,
                url=document.url,
            )
            for index, (text, path, page) in enumerate(pieces)
        ]


# ---------------------------------------------------------------------------
# Merging small sections
# ---------------------------------------------------------------------------


def _can_merge(
    group: list[Section],
    group_tokens: int,
    section: Section,
    tokens: int,
    config: ChunkConfig,
) -> bool:
    """Whether `section` may join the pending group of small sections.

    Only when one side is tiny (under `min_chunk_size`): two sibling sections that
    are each a real chunk stay apart, because gluing them together is exactly the
    boundary-blurring the baseline is criticised for. A tiny side merges in either
    direction, so a one-liner at the end of a run of siblings still finds a home.

    "Sibling" is judged against the group's LAST section: the candidate must be its
    sibling (same parent) or its child (a short intro merging with its first
    subsection). Judging against the first section instead lets a heading-only `A`
    pull in `B.1` — both live under the root, yet A.1 and B.1 would share a chunk
    while sharing no parent, which is the cross-section blur this chunker exists to
    prevent.
    """
    if group_tokens + tokens > config.chunk_size:
        return False
    if group_tokens >= config.min_chunk_size and tokens >= config.min_chunk_size:
        return False
    last = group[-1]
    return section.parent in (last.parent, last.path)


def _emit_group(group: list[Section]) -> tuple[str, list[str], int | None]:
    """One chunk from a run of merged sections, attributed to their common parent."""
    text = JOIN.join(_section_text(section) for section in group)
    return text, _common_prefix([section.path for section in group]), _first_page(group)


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
    return _blocks_text(section.blocks)


def _blocks_text(blocks: list[ContentBlock]) -> str:
    return JOIN.join(text for text in (block.text.strip() for block in blocks) if text)


def _is_caption_of(group: list[Section], section: Section) -> bool:
    """Whether the pending group is nothing but headings above a table section.

    `# Appendix` then `## Rates` then a table: `Appendix` has no body, and a table
    section cannot be merged into, so without this it would be emitted as a
    one-word chunk. Its text is not lost by dropping it — it is the first element of
    the `Appendix > Rates` caption every piece of that table opens with. Only for a
    table section: a prose chunk carries its path in the payload, not in its text,
    so there the heading would really disappear.
    """
    return _has_table(section) and all(
        len(member.blocks) == 1
        and member.blocks[0].block_type is BlockType.HEADING
        and section.path[: len(member.path)] == member.path
        for member in group
    )


def _has_table(section: Section) -> bool:
    return any(block.block_type is BlockType.TABLE for block in section.blocks)


# ---------------------------------------------------------------------------
# Chunking one section on its own: oversized, or holding a table
# ---------------------------------------------------------------------------


def _section_windows(
    section: Section,
    config: ChunkConfig,
    encoding: tiktoken.Encoding,
) -> list[tuple[str, int | None]]:
    """The section as runs of prose separated by its tables, each run chunked alone.

    A heading followed directly by a table is not emitted as a prose run: its text
    is already the last element of the caption every table piece opens with, and on
    its own it would be a one-word chunk that matches everything weakly.
    """
    windows: list[tuple[str, int | None]] = []
    prose: list[ContentBlock] = []

    for block in section.blocks:
        if block.block_type is not BlockType.TABLE:
            prose.append(block)
            continue
        if len(prose) == 1 and prose[0].block_type is BlockType.HEADING:
            prose = []
        windows.extend(_prose_windows(prose, config, encoding))
        windows.extend(_table_windows(block, section.path, config, encoding))
        prose = []

    windows.extend(_prose_windows(prose, config, encoding))
    return windows


def _prose_windows(
    blocks: list[ContentBlock],
    config: ChunkConfig,
    encoding: tiktoken.Encoding,
) -> list[tuple[str, int | None]]:
    """One chunk if the run fits, otherwise overlapping windows inside the run."""
    text = _blocks_text(blocks)
    if not text:
        return []
    if len(encoding.encode(text)) <= config.chunk_size:
        return [(text, blocks[0].page_number)]
    return _split_blocks(blocks, config, encoding)


def _table_windows(
    block: ContentBlock,
    path: list[str],
    config: ChunkConfig,
    encoding: tiktoken.Encoding,
) -> list[tuple[str, int | None]]:
    """The table, whole or cut by row, each piece prefixed with its caption.

    The caption is repeated on every piece, not just the first, for the same reason
    the header row is: piece two of a split table otherwise carries column names but
    no hint of what the table is about. No overlap between pieces — the repeated
    header and caption are the context a following piece needs, and an overlapping
    row would be a duplicate fact in two chunks.
    """
    caption = " > ".join(path)
    reserved = len(encoding.encode(caption)) + len(encoding.encode(JOIN)) if caption else 0
    pieces = split_table(block.text, config.chunk_size - reserved, encoding)
    return [
        (f"{caption}{JOIN}{piece}" if caption else piece, block.page_number) for piece in pieces
    ]


def _split_blocks(
    blocks: list[ContentBlock],
    config: ChunkConfig,
    encoding: tiktoken.Encoding,
) -> list[tuple[str, int | None]]:
    """Greedy windows over a run of prose blocks, overlapping only with each other.

    Paragraph boundaries come for free: each block is its own piece, and `_split`
    only cuts a block that alone exceeds the budget. The carry is reset per call, so
    the overlap can never reach into the next section, nor across a table.
    """
    windows: list[tuple[str, int | None]] = []
    buffer: list[str] = []
    page: int | None = None
    used = 0
    carry = ""
    join_cost = len(encoding.encode(JOIN))
    # Parts are cut to leave room for the carried tail: a part cut at the full
    # `chunk_size` could never share a window with the overlap, so every window after
    # the first would silently overflow the budget by `chunk_overlap` tokens.
    limit = config.chunk_size - config.chunk_overlap - join_cost

    for block in blocks:
        for part in _split(block.text, limit, encoding):
            tokens = len(encoding.encode(part))
            cost = tokens + (join_cost if buffer or carry else 0)
            if buffer and used + cost > config.chunk_size:
                emitted = JOIN.join([carry, *buffer] if carry else buffer)
                windows.append((emitted, page))
                carry = _tail(emitted, config.chunk_overlap, encoding)
                buffer, page, used = [], None, len(encoding.encode(carry))
                cost = tokens + (join_cost if carry else 0)

            if not buffer:
                page = block.page_number
            buffer.append(part)
            used += cost

    if buffer:
        windows.append((JOIN.join([carry, *buffer] if carry else buffer), page))

    return windows
