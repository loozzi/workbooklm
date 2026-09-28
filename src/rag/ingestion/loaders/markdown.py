# /src/rag/ingestion/loaders/markdown.py

import re

from rag.schemas import BlockType, ContentBlock

HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")

TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")

PERMALINK_RE = re.compile(r"\s*[¶#]+\s*$")

SEGMENT_RE = re.compile(r"\n\s*\n")


def clean(text: str) -> str:
    """Drop the emphasis markers a producer wraps headings in, and squeeze space."""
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
            segments.append((BlockType.TABLE, None, "\n".join(line.strip() for line in lines)))
            continue

        heading = HEADING_RE.match(lines[0])
        if heading and len(lines) == 1:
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
    """Parse Markdown into blocks, tracking the heading trail as it goes."""
    stack = [] if section_stack is None else section_stack
    blocks: list[ContentBlock] = []

    for block_type, level, body in parse_segments(text):
        if block_type is BlockType.HEADING and level is not None:
            del stack[level - 1 :]
            stack.append(body)

        blocks.append(
            ContentBlock(
                text=body,
                block_type=block_type,
                page_number=page_number,
                section_path=list(stack),
                heading_level=level,
            )
        )

    return blocks


def first_heading(blocks: list[ContentBlock]) -> str | None:
    """The document's first heading, the usual fallback title."""
    return next((b.text for b in blocks if b.block_type is BlockType.HEADING), None)
