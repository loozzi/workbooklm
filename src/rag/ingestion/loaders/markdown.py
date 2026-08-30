# /src/rag/ingestion/loaders/markdown.py
"""Markdown → ContentBlocks, shared by every loader whose input is (or becomes) Markdown.

Four inputs converge here: pymupdf4llm hands the PDF loader Markdown, trafilatura is
asked for Markdown so the web loader's `manual` method keeps a page's heading
structure, `jina` and `crawl4ai` return Markdown natively, and an uploaded `.md` file
already is Markdown. Parsing it in one place is what makes a `## Heading` produce the
same `section_path` whatever produced it. Two copies of this would drift, and the
drift would surface as inconsistent citations rather than as a test failure.

The contract is deliberately narrow — headings, tables and paragraphs, which is
exactly what `BlockType` names. Inline emphasis, links and lists are left in the text:
they are content, and stripping them would change what the embedder sees for no gain.
"""

import re

from rag.schemas import BlockType, ContentBlock

# A markdown ATX heading: capture depth and text. pymupdf4llm emits headings bolded
# ("# **Chapter 3**"), so the emphasis markers are stripped separately.
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")

# A pipe-table row. A segment counts as a table when every one of its lines matches,
# which keeps a paragraph that merely contains a pipe from being read as a table.
TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")

# The permalink anchor Sphinx/MkDocs append to a heading, at the very end only.
PERMALINK_RE = re.compile(r"\s*[¶#]+\s*$")

# Blank lines are the segment boundary — what every Markdown producer puts between a
# heading, a paragraph and a table.
SEGMENT_RE = re.compile(r"\n\s*\n")


def clean(text: str) -> str:
    """Drop the emphasis markers a producer wraps headings in, and squeeze space.

    Only the markers are removed, not the words: '**Chapter 3**' is a typesetting
    fact about the document, and leaving the asterisks in would put them in every
    section_path and in the text an embedder sees.

    The trailing pilcrow goes for the same reason and is worth naming, because it is
    not a typo: Sphinx and MkDocs append '¶' to every heading as its permalink
    anchor, so 'Awaitables¶' is what the extractor legitimately reads off
    docs.python.org and off most library documentation on the web. Only a trailing
    one is touched — mid-sentence, a pilcrow is a real character about typography.
    """
    squeezed = re.sub(r"\s+", " ", text.replace("**", "").replace("__", "")).strip()
    return PERMALINK_RE.sub("", squeezed).strip()


def parse_segments(text: str) -> list[tuple[BlockType, int | None, str]]:
    """Split Markdown into typed `(block_type, heading_level, text)` segments."""
    segments: list[tuple[BlockType, int | None, str]] = []

    for segment in SEGMENT_RE.split(text):
        lines = [line for line in segment.splitlines() if line.strip()]
        if not lines:
            continue

        if all(TABLE_ROW_RE.match(line) for line in lines):
            # Kept as markdown rather than parsed into rows: markdown is what
            # survives the trip into an embedding and back out into a prompt. An LLM
            # reads a pipe table; a chunk of [["a","b"],["c","d"]] embeds as
            # punctuation. The whole table is one segment so a table chunker can keep
            # it intact.
            segments.append((BlockType.TABLE, None, "\n".join(line.strip() for line in lines)))
            continue

        heading = HEADING_RE.match(lines[0])
        if heading and len(lines) == 1:
            # Single line only. A '#' opening a multi-line segment is far more likely
            # to be a numbered list item or an issue reference than a heading with
            # body text glued to it.
            title = clean(heading.group(2))
            if title:
                segments.append((BlockType.HEADING, len(heading.group(1)), title))
            continue

        body = clean(" ".join(line.strip() for line in lines))
        if body:
            segments.append((BlockType.PARAGRAPH, None, body))

    return segments


def to_blocks(
    text: str,
    *,
    page_number: int | None = None,
    section_stack: list[str] | None = None,
) -> list[ContentBlock]:
    """Parse Markdown into blocks, tracking the heading trail as it goes.

    `section_stack` is mutated in place and can be passed across calls, because a
    heading on page 3 still governs page 4 — the PDF loader parses one page at a
    time and needs the trail to survive the page boundary. Callers with a single
    document (web, text) can ignore it.
    """
    stack = [] if section_stack is None else section_stack
    blocks: list[ContentBlock] = []

    for block_type, level, body in parse_segments(text):
        if block_type is BlockType.HEADING and level is not None:
            # Truncate to the parent level before pushing: an H2 after an H3 replaces
            # that H3 rather than nesting under it. Markdown depth is used directly,
            # so a document that skips from # to ### leaves a gap — harmless, the
            # trail stays in the right order.
            del stack[level - 1 :]
            stack.append(body)

        blocks.append(
            ContentBlock(
                text=body,
                block_type=block_type,
                page_number=page_number,
                # A heading's own path includes itself, so a chunk made of the heading
                # plus its first paragraph is attributed to the section it opens
                # rather than to the one above it.
                section_path=list(stack),
                heading_level=level,
            )
        )

    return blocks


def first_heading(blocks: list[ContentBlock]) -> str | None:
    """The document's first heading, the usual fallback title."""
    return next((b.text for b in blocks if b.block_type is BlockType.HEADING), None)
