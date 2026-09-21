# /tests/unit/rag/test_chunk_offsets.py
"""char_start / char_end: both chunkers, one coordinate system.

Evaluation scores a chunker by overlapping its chunks' ranges with evidence spans
marked on `LoadedDocument.canonical()` (evaluation.md §3.1), so a wrong offset is a
wrong score with no error anywhere. The invariants: every chunk has a range inside
the canonical text, its content really is at that range, no source text falls
outside every range, and the two ways `canonical.find(chunk.text)` goes wrong —
repeated text and re-joined text — do not happen here.
"""

import uuid

import pytest

from rag.ingestion.chunkers.recursive import JOIN, RecursiveChunker
from rag.ingestion.chunkers.structural import StructuralChunker
from rag.schemas import BlockType, ChunkConfig, ContentBlock, LoadedDocument


def heading(text: str, path: list[str], page: int = 1) -> ContentBlock:
    return ContentBlock(
        text=text,
        block_type=BlockType.HEADING,
        section_path=path,
        heading_level=len(path),
        page_number=page,
    )


def paragraph(text: str, path: list[str], page: int = 1) -> ContentBlock:
    return ContentBlock(
        text=text, block_type=BlockType.PARAGRAPH, section_path=path, page_number=page
    )


def table(text: str, path: list[str], page: int = 1) -> ContentBlock:
    return ContentBlock(text=text, block_type=BlockType.TABLE, section_path=path, page_number=page)


def sentences(prefix: str, count: int) -> str:
    return " ".join(f"{prefix}{index} ends here." for index in range(count))


PIPE_TABLE = "\n".join(["| k | v |", "|---|---|", *(f"| r{i} | {i} |" for i in range(80))])

DOCUMENT = LoadedDocument(
    source_id=uuid.uuid4(),
    title="Doc",
    blocks=[
        paragraph("  Cover page with padding.  ", []),
        heading("Intro", ["Intro"]),
        paragraph(sentences("i", 60), ["Intro"]),
        paragraph(sentences("j", 5), ["Intro"], page=2),
        heading("Data", ["Data"], page=2),
        table(PIPE_TABLE, ["Data"], page=2),
        heading("Tiny", ["Tiny"], page=3),
        paragraph("x", ["Tiny"], page=3),
    ],
)

CHUNKERS = {
    "recursive": lambda: RecursiveChunker("pdf"),
    "structural": lambda: StructuralChunker("pdf"),
}
CONFIG = ChunkConfig(chunk_size=64, chunk_overlap=8, min_chunk_size=10)


def content_parts(text: str) -> list[str]:
    """The pieces of a chunk that must be verbatim source.

    Table chunks open with a caption and repeat the header row — context copied
    from elsewhere — so only their data rows are checked.
    """
    if "|---|" in text:
        return [line for line in text.splitlines() if line.startswith("| r")]
    return [part for part in text.split(JOIN) if part]


@pytest.mark.parametrize("name", CHUNKERS)
def test_every_chunk_has_a_range_inside_the_canonical_text(name):
    canonical = DOCUMENT.canonical().text

    for chunk in CHUNKERS[name]().chunk(DOCUMENT, CONFIG):
        assert chunk.char_start is not None and chunk.char_end is not None
        assert 0 <= chunk.char_start < chunk.char_end <= len(canonical)


@pytest.mark.parametrize("name", CHUNKERS)
def test_a_chunks_content_is_found_in_order_inside_its_range(name):
    canonical = DOCUMENT.canonical().text

    for chunk in CHUNKERS[name]().chunk(DOCUMENT, CONFIG):
        window = canonical[chunk.char_start : chunk.char_end]
        cursor = 0
        for part in content_parts(chunk.text):
            found = window.find(part, cursor)
            assert found >= 0, f"{part!r} not in chunk {chunk.chunk_index}'s range"
            cursor = found + len(part)


@pytest.mark.parametrize("name", CHUNKERS)
def test_no_source_text_falls_outside_every_chunks_range(name):
    canonical = DOCUMENT.canonical()
    chunks = CHUNKERS[name]().chunk(DOCUMENT, CONFIG)
    covered = [False] * len(canonical.text)
    for chunk in chunks:
        for index in range(chunk.char_start, chunk.char_end):
            covered[index] = True

    for block, start in zip(DOCUMENT.blocks, canonical.block_starts, strict=True):
        stripped_start = start + len(block.text) - len(block.text.lstrip())
        stripped_end = start + len(block.text.rstrip())
        if name == "recursive" and len(block.text.strip()) < 3:
            continue  # the baseline drops a runt tail by design (_drop_runts)
        # Whitespace between two pieces (the newline between two table pieces' rows,
        # the space where a sentence split fell) belongs to no chunk, and needn't.
        missed = [
            index
            for index in range(stripped_start, stripped_end)
            if not covered[index] and not canonical.text[index].isspace()
        ]
        assert not missed, f"{block.text[:30]!r} has uncovered source at {missed[:5]}"


def test_repeated_text_points_at_its_own_occurrence_not_the_first():
    """A running header on every page is exactly where `find` would lie."""
    doc = LoadedDocument(
        source_id=uuid.uuid4(),
        title="Doc",
        blocks=[
            heading("One", ["One"]),
            paragraph("Company Confidential", ["One"]),
            heading("Two", ["Two"]),
            paragraph("Company Confidential", ["Two"]),
        ],
    )
    config = ChunkConfig(chunk_size=64, chunk_overlap=0, min_chunk_size=1)
    canonical = doc.canonical()

    chunks = StructuralChunker("pdf").chunk(doc, config)

    second = next(c for c in chunks if c.section_path == ["Two"])
    assert second.char_start == canonical.block_starts[2]
    assert second.char_end == canonical.block_starts[3] + len("Company Confidential")


@pytest.mark.parametrize("name", CHUNKERS)
def test_a_hard_cut_through_multibyte_text_keeps_offsets_exact(name):
    """No sentence boundary to cut at: slices fall mid-word, and Vietnamese
    characters are several bytes, so a decoded token slice would carry a
    replacement glyph and every later offset would drift."""
    text = " ".join(["Điểm đánh giá môn học của sinh viên trường đại học"] * 40)
    doc = LoadedDocument(source_id=uuid.uuid4(), title="Doc", blocks=[paragraph(text, [])])
    canonical = doc.canonical().text

    chunks = CHUNKERS[name]().chunk(doc, ChunkConfig(chunk_size=32, chunk_overlap=0))

    assert len(chunks) > 1
    for chunk in chunks:
        assert "�" not in chunk.text
        assert canonical[chunk.char_start : chunk.char_end] == chunk.text


def test_offsets_do_not_depend_on_the_chunker_only_on_the_document():
    """The property labels rely on: both chunkers index the same string."""
    canonical = DOCUMENT.canonical().text
    for name in CHUNKERS:
        chunks = CHUNKERS[name]().chunk(DOCUMENT, CONFIG)
        tiny = next(c for c in chunks if c.text.endswith("x"))
        assert canonical[tiny.char_end - 1] == "x"
