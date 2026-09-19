# /tests/unit/rag/test_structural_chunker.py
"""StructuralChunker: sections first, token budget second.

Documents are built by hand so each test controls exactly which heading level sits
where. The assertions are invariants (source-aware-chunking.md §8) rather than exact
output: no chunk crosses into an unrelated section, overlap never crosses a heading,
short sections are merged rather than dropped, and nothing is lost.
"""

import uuid

import pytest
import tiktoken

from rag.ingestion.chunkers.base import validate_chunk
from rag.ingestion.chunkers.structural import StructuralChunker, group_sections
from rag.schemas import BlockType, ChunkConfig, ChunkerError, ContentBlock, LoadedDocument

ENCODING = tiktoken.get_encoding("cl100k_base")


def tokens(text: str) -> int:
    return len(ENCODING.encode(text))


def heading(text: str, path: list[str], page: int | None = None) -> ContentBlock:
    return ContentBlock(
        text=text,
        block_type=BlockType.HEADING,
        section_path=path,
        heading_level=len(path),
        page_number=page,
    )


def paragraph(text: str, path: list[str], page: int | None = None) -> ContentBlock:
    return ContentBlock(
        text=text, block_type=BlockType.PARAGRAPH, section_path=path, page_number=page
    )


def table(text: str, path: list[str], page: int | None = None) -> ContentBlock:
    return ContentBlock(text=text, block_type=BlockType.TABLE, section_path=path, page_number=page)


def pipe_table(rows: int) -> str:
    return "\n".join(["| name | value |", "|---|---|", *(f"| r{i} | {i} |" for i in range(rows))])


def document(
    *blocks: ContentBlock, url: str | None = None, title: str | None = None
) -> LoadedDocument:
    return LoadedDocument(source_id=uuid.uuid4(), blocks=list(blocks), url=url, title=title)


def words(prefix: str, count: int) -> str:
    # Distinct words so a leaked overlap is attributable to the section it came from.
    return " ".join(f"{prefix}{index}" for index in range(count))


def sentences(prefix: str, count: int) -> str:
    # Real sentence boundaries, so a split never falls back to a mid-word token cut
    # and a word-level "nothing lost" check means what it says.
    return " ".join(f"{prefix}{index} ends here." for index in range(count))


# ---------------------------------------------------------------------------
# group_sections — pure, no tokenizer
# ---------------------------------------------------------------------------


def test_every_heading_opens_a_section_and_the_preamble_is_its_own():
    blocks = [
        paragraph("Cover page.", []),
        heading("A", ["A"]),
        paragraph("a body", ["A"]),
        heading("A.1", ["A", "A.1"]),
        paragraph("a1 body", ["A", "A.1"]),
        heading("B", ["B"]),
    ]

    sections = group_sections(blocks)

    assert [s.path for s in sections] == [[], ["A"], ["A", "A.1"], ["B"]]
    assert [s.level for s in sections] == [0, 1, 2, 1]
    assert [len(s.blocks) for s in sections] == [1, 2, 2, 1]


# ---------------------------------------------------------------------------
# Packing
# ---------------------------------------------------------------------------


def test_a_section_that_fits_is_one_chunk_with_the_sections_path():
    config = ChunkConfig(chunk_size=200, chunk_overlap=0, min_chunk_size=10)
    doc = document(
        heading("Intro", ["Intro"], page=1),
        paragraph(words("i", 60), ["Intro"], page=1),
        heading("Method", ["Method"], page=2),
        paragraph(words("m", 60), ["Method"], page=2),
    )

    chunks = StructuralChunker("pdf").chunk(doc, config)

    assert [c.section_path for c in chunks] == [["Intro"], ["Method"]]
    assert [c.page_number for c in chunks] == [1, 2]
    assert chunks[1].text.startswith("Method")


def test_an_oversized_section_is_split_inside_itself_and_overlap_stays_inside():
    config = ChunkConfig(chunk_size=64, chunk_overlap=16, min_chunk_size=10)
    doc = document(
        heading("Big", ["Big"]),
        paragraph(words("big", 150), ["Big"]),
        heading("Next", ["Next"]),
        paragraph(words("next", 30), ["Next"]),
    )

    chunks = StructuralChunker("text").chunk(doc, config)
    big = [c for c in chunks if c.section_path == ["Big"]]
    following = [c for c in chunks if c.section_path == ["Next"]]

    assert len(big) > 1
    assert all(tokens(c.text) <= 64 for c in big)
    # Overlap is real inside the section...
    for previous, current in zip(big, big[1:], strict=False):
        tail = ENCODING.decode(ENCODING.encode(previous.text)[-16:]).strip()
        assert current.text.startswith(tail)
    # ...and never crosses the heading into the next one.
    assert len(following) == 1
    assert "big" not in following[0].text
    assert following[0].text.startswith("Next")


def test_tiny_siblings_merge_under_their_common_parent():
    config = ChunkConfig(chunk_size=200, chunk_overlap=0, min_chunk_size=20)
    doc = document(
        heading("Dates", ["Dates"]),
        heading("Start", ["Dates", "Start"]),
        paragraph("1 March", ["Dates", "Start"]),
        heading("Deadline", ["Dates", "Deadline"]),
        paragraph("5 March", ["Dates", "Deadline"]),
    )

    chunks = StructuralChunker("text").chunk(doc, config)

    assert len(chunks) == 1
    assert chunks[0].section_path == ["Dates"]
    assert "5 March" in chunks[0].text


def test_a_tiny_section_never_merges_into_an_uncle():
    config = ChunkConfig(chunk_size=200, chunk_overlap=0, min_chunk_size=20)
    doc = document(
        heading("A", ["A"]),
        heading("A.1", ["A", "A.1"]),
        paragraph("tiny", ["A", "A.1"]),
        heading("B", ["B"]),
        heading("B.1", ["B", "B.1"]),
        paragraph("also tiny", ["B", "B.1"]),
    )

    chunks = StructuralChunker("text").chunk(doc, config)

    for chunk in chunks:
        # No chunk holds content from both A's and B's subtree.
        assert not ("A.1" in chunk.text and "B.1" in chunk.text)


def test_two_real_sibling_sections_are_not_glued_together():
    config = ChunkConfig(chunk_size=500, chunk_overlap=0, min_chunk_size=20)
    doc = document(
        heading("One", ["One"]),
        paragraph(words("one", 60), ["One"]),
        heading("Two", ["Two"]),
        paragraph(words("two", 60), ["Two"]),
    )

    chunks = StructuralChunker("text").chunk(doc, config)

    assert [c.section_path for c in chunks] == [["One"], ["Two"]]


def test_a_short_section_is_never_dropped():
    config = ChunkConfig(chunk_size=64, chunk_overlap=0, min_chunk_size=50)
    doc = document(
        heading("Body", ["Body"]),
        paragraph(words("b", 60), ["Body"]),
        heading("Deadline", ["Deadline"]),
        paragraph("5 March", ["Deadline"]),
    )

    chunks = StructuralChunker("text").chunk(doc, config)

    assert any("5 March" in c.text for c in chunks)


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------


def test_a_table_that_fits_is_its_own_chunk_captioned_by_its_section():
    config = ChunkConfig(chunk_size=300, chunk_overlap=0, min_chunk_size=20)
    doc = document(
        heading("Results", ["Results"], page=4),
        paragraph("Revenue grew in every quarter.", ["Results"], page=4),
        table(pipe_table(3), ["Results"], page=5),
        paragraph("Costs were flat.", ["Results"], page=5),
    )

    chunks = StructuralChunker("pdf").chunk(doc, config)
    tables = [c for c in chunks if "|---|" in c.text]

    assert len(tables) == 1
    assert tables[0].text == f"Results\n\n{pipe_table(3)}"
    assert tables[0].page_number == 5
    # Never glued to prose on either side.
    assert "Revenue" not in tables[0].text and "Costs" not in tables[0].text
    assert any("Costs were flat." in c.text for c in chunks)


def test_a_small_table_section_is_not_merged_into_a_tiny_sibling():
    config = ChunkConfig(chunk_size=300, chunk_overlap=0, min_chunk_size=50)
    doc = document(
        heading("Note", ["Note"]),
        paragraph("tiny", ["Note"]),
        heading("Data", ["Data"]),
        table(pipe_table(2), ["Data"]),
    )

    chunks = StructuralChunker("text").chunk(doc, config)

    assert [c.text for c in chunks if "|---|" in c.text] == [f"Data\n\n{pipe_table(2)}"]


def test_a_heading_directly_above_a_table_is_its_caption_not_a_chunk_of_its_own():
    doc = document(heading("Prices", ["Prices"]), table(pipe_table(2), ["Prices"]))

    chunks = StructuralChunker("text").chunk(doc, ChunkConfig())

    assert [c.text for c in chunks] == [f"Prices\n\n{pipe_table(2)}"]


def test_every_piece_of_an_oversized_table_repeats_caption_and_header():
    config = ChunkConfig(chunk_size=64, chunk_overlap=8, min_chunk_size=10)
    doc = document(
        heading("Appendix", ["Appendix"]),
        heading("Rates", ["Appendix", "Rates"]),
        table(pipe_table(80), ["Appendix", "Rates"]),
    )

    chunks = StructuralChunker("text").chunk(doc, config)

    assert len(chunks) > 1
    for chunk in chunks:
        assert chunk.text.startswith("Appendix > Rates\n\n| name | value |\n|---|---|")
        assert chunk.section_path == ["Appendix", "Rates"]
        assert tokens(chunk.text) <= 64
    rows = [line for c in chunks for line in c.text.splitlines()[4:]]
    assert rows == pipe_table(80).splitlines()[2:]


# ---------------------------------------------------------------------------
# section_path root (source-aware-chunking.md §4)
# ---------------------------------------------------------------------------


def test_a_preamble_chunk_is_rooted_at_the_document_title_for_pdf_and_web():
    config = ChunkConfig(chunk_size=200, chunk_overlap=0, min_chunk_size=5)
    doc = document(
        paragraph(words("cover", 30), [], page=1),
        heading("Intro", ["Intro"], page=2),
        paragraph(words("i", 30), ["Intro"], page=2),
        title="Annual Report",
        url="https://example.com/r",
    )

    for source_type in ("pdf", "web"):
        chunks = StructuralChunker(source_type).chunk(doc, config)
        assert [c.section_path for c in chunks] == [["Annual Report"], ["Intro"]]


def test_a_flat_web_page_is_rooted_at_its_title_on_every_chunk():
    config = ChunkConfig(chunk_size=64, chunk_overlap=8)
    doc = document(
        paragraph(sentences("s", 40), []), title="A Flat Page", url="https://example.com/"
    )

    chunks = StructuralChunker("web").chunk(doc, config)

    assert len(chunks) > 1
    assert all(c.section_path == ["A Flat Page"] for c in chunks)


def test_merged_root_siblings_are_rooted_at_the_title_too():
    config = ChunkConfig(chunk_size=200, chunk_overlap=0, min_chunk_size=50)
    doc = document(
        heading("A", ["A"], page=1),
        paragraph("tiny", ["A"], page=1),
        heading("B", ["B"], page=1),
        paragraph("tiny too", ["B"], page=1),
        title="Doc",
    )

    (chunk,) = StructuralChunker("pdf").chunk(doc, config)

    assert chunk.section_path == ["Doc"]


def test_a_text_source_keeps_its_empty_section_path():
    doc = document(paragraph("A short note.", []), title="notes.txt")

    (chunk,) = StructuralChunker("text").chunk(doc, ChunkConfig())

    assert chunk.section_path == []


# ---------------------------------------------------------------------------
# Contract
# ---------------------------------------------------------------------------


def test_nothing_is_lost_every_chunk_validates_and_indexes_are_contiguous():
    config = ChunkConfig(chunk_size=64, chunk_overlap=8, min_chunk_size=20)
    blocks = [
        paragraph("Preamble text.", [], page=1),
        heading("A", ["A"], page=1),
        paragraph(sentences("a", 40), ["A"], page=1),
        heading("A.1", ["A", "A.1"], page=2),
        paragraph("short", ["A", "A.1"], page=2),
        heading("B", ["B"], page=3),
        paragraph(words("b", 20), ["B"], page=3),
    ]
    doc = document(*blocks, title="Report")

    chunks = StructuralChunker("pdf").chunk(doc, config)
    joined = " ".join(c.text for c in chunks).split()

    for block in blocks:
        assert all(word in joined for word in block.text.split())
    for chunk in chunks:
        validate_chunk(chunk)
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))


def test_the_same_input_yields_the_same_chunks():
    config = ChunkConfig(chunk_size=64, chunk_overlap=8)
    doc = document(heading("A", ["A"]), paragraph(words("a", 200), ["A"]))
    chunker = StructuralChunker("text")

    assert chunker.chunk(doc, config) == chunker.chunk(doc, config)


def test_a_web_chunk_gets_the_documents_url():
    doc = document(heading("A", ["A"]), paragraph("body", ["A"]), url="https://example.com/")

    chunks = StructuralChunker("web").chunk(doc, ChunkConfig())

    assert all(c.url == "https://example.com/" for c in chunks)


def test_an_overlap_that_never_advances_is_refused():
    doc = document(paragraph("text", []))

    with pytest.raises(ChunkerError):
        StructuralChunker("text").chunk(doc, ChunkConfig(chunk_size=64, chunk_overlap=64))


def test_a_document_whose_blocks_are_all_blank_fails_instead_of_returning_nothing():
    doc = document(paragraph("   ", []))

    with pytest.raises(ChunkerError):
        StructuralChunker("text").chunk(doc, ChunkConfig())
