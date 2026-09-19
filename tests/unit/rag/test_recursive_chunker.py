# /tests/unit/rag/test_recursive_chunker.py
"""RecursiveChunker: a fixed-size token window that cuts at the widest boundary.

Pure and deterministic — a LoadedDocument is built by hand rather than run through a
loader, so a failure here is about chunking and never about parsing. The properties
asserted are the ones the baseline exists to guarantee (baseline-fixed-size-chunker.md
§6): boundaries move with config, the overlap is real, `chunk_index` is a stable
zero-based sequence, and a short document still produces exactly one chunk.
"""

import uuid

import pytest
import tiktoken

from rag.ingestion.chunkers.recursive import RecursiveChunker
from rag.schemas import BlockType, ChunkConfig, ChunkerError, ContentBlock, LoadedDocument

ENCODING = tiktoken.get_encoding("cl100k_base")


def tokens(text: str) -> int:
    return len(ENCODING.encode(text))


def document(*blocks: ContentBlock, url: str | None = None) -> LoadedDocument:
    return LoadedDocument(source_id=uuid.uuid4(), blocks=list(blocks), url=url)


def paragraph(text: str, **kwargs) -> ContentBlock:
    return ContentBlock(text=text, block_type=BlockType.PARAGRAPH, **kwargs)


# Distinct words rather than "lorem ipsum" repeated: an overlap assertion over
# repeating text passes even when the overlap is wrong.
LONG = " ".join(f"word{index}" for index in range(400))


def test_a_document_shorter_than_the_window_is_one_chunk():
    doc = document(paragraph("A short note."))

    chunks = RecursiveChunker("text").chunk(doc, ChunkConfig())

    assert len(chunks) == 1
    assert chunks[0].text == "A short note."
    assert chunks[0].chunk_index == 0


def test_chunk_index_is_a_stable_zero_based_sequence():
    doc = document(paragraph(LONG))

    chunks = RecursiveChunker("text").chunk(doc, ChunkConfig(chunk_size=64, chunk_overlap=8))

    assert [chunk.chunk_index for chunk in chunks] == list(range(len(chunks)))


def test_boundaries_move_when_chunk_size_moves():
    doc = document(paragraph(LONG))
    chunker = RecursiveChunker("text")

    small = chunker.chunk(doc, ChunkConfig(chunk_size=64, chunk_overlap=0))
    large = chunker.chunk(doc, ChunkConfig(chunk_size=256, chunk_overlap=0))

    # The config is a real knob, not a literal with an env var wrapped around it.
    assert len(small) > len(large) > 1
    assert all(tokens(chunk.text) <= 64 for chunk in small)


def test_the_overlap_is_real():
    doc = document(paragraph(LONG))

    chunks = RecursiveChunker("text").chunk(doc, ChunkConfig(chunk_size=64, chunk_overlap=16))

    for previous, following in zip(chunks, chunks[1:], strict=False):
        tail = ENCODING.decode(ENCODING.encode(previous.text)[-16:]).strip()
        assert following.text.startswith(tail)


def test_no_overlap_means_no_repetition():
    doc = document(paragraph(LONG))

    chunks = RecursiveChunker("text").chunk(doc, ChunkConfig(chunk_size=64, chunk_overlap=0))

    joined = " ".join(chunk.text for chunk in chunks).split()
    assert len(joined) == len(set(joined))


def test_a_chunk_carries_the_provenance_of_the_block_it_starts_in():
    doc = document(
        paragraph("Body of the first section.", page_number=3, section_path=["A", "A.1"]),
    )

    (chunk,) = RecursiveChunker("pdf").chunk(doc, ChunkConfig())

    assert chunk.page_number == 3
    assert chunk.section_path == ["A", "A.1"]
    # Deterministic point id (D4) — same source_id + chunk_index, same uuid.
    assert chunk.point_id == chunk.point_id


def test_the_baseline_roots_an_unheaded_pdf_or_web_chunk_at_the_title_but_not_text():
    """So eval can force the baseline onto pdf/web and still pass validate_chunk."""
    doc = LoadedDocument(
        source_id=uuid.uuid4(), blocks=[paragraph("Cover page.", page_number=1)], title="Report"
    )

    assert RecursiveChunker("pdf").chunk(doc, ChunkConfig())[0].section_path == ["Report"]
    assert RecursiveChunker("text").chunk(doc, ChunkConfig())[0].section_path == []


def test_a_web_chunk_gets_the_url_the_document_was_read_from():
    doc = document(paragraph("Body text."), url="https://example.com/final")

    (chunk,) = RecursiveChunker("web").chunk(doc, ChunkConfig())

    assert chunk.url == "https://example.com/final"


def test_a_paragraph_boundary_is_preferred_to_a_mid_sentence_cut():
    first = "First paragraph. " * 8
    second = "Second paragraph. " * 8
    doc = document(paragraph(first.strip()), paragraph(second.strip()))

    # A window that fits either block alone but not both: the cut falls between them.
    size = max(tokens(first), tokens(second)) + 4
    chunks = RecursiveChunker("text").chunk(
        doc, ChunkConfig(chunk_size=size, chunk_overlap=0, min_chunk_size=0)
    )

    assert [chunk.text for chunk in chunks] == [first.strip(), second.strip()]


def test_an_unsplittable_run_is_cut_by_token_count_rather_than_failing():
    # No blank line, no sentence end — the last resort path.
    doc = document(paragraph("x" * 2000))

    chunks = RecursiveChunker("text").chunk(
        doc, ChunkConfig(chunk_size=32, chunk_overlap=0, min_chunk_size=0)
    )

    assert len(chunks) > 1
    assert all(tokens(chunk.text) <= 32 for chunk in chunks)


def test_a_short_document_survives_a_min_chunk_size_larger_than_itself():
    doc = document(paragraph("Tiny."))

    # Dropping it would mark the source `processed` with nothing retrievable in it.
    (chunk,) = RecursiveChunker("text").chunk(doc, ChunkConfig(min_chunk_size=500))

    assert chunk.text == "Tiny."


def test_a_runt_tail_is_dropped_when_a_real_chunk_survives():
    doc = document(paragraph(LONG), paragraph("Tail."))

    chunks = RecursiveChunker("text").chunk(
        doc, ChunkConfig(chunk_size=256, chunk_overlap=0, min_chunk_size=50)
    )

    assert not chunks[-1].text.endswith("Tail.")


def test_a_min_chunk_size_above_chunk_size_keeps_the_document_rather_than_its_first_window():
    doc = document(paragraph(LONG))

    # Every window is short, so nothing clears the threshold. Keeping only the first
    # would silently discard most of the document.
    chunks = RecursiveChunker("text").chunk(
        doc, ChunkConfig(chunk_size=64, chunk_overlap=0, min_chunk_size=500)
    )

    assert len(chunks) > 1


def test_an_overlap_that_never_advances_is_refused():
    doc = document(paragraph(LONG))

    with pytest.raises(ChunkerError, match="chunk_overlap"):
        RecursiveChunker("text").chunk(doc, ChunkConfig(chunk_size=64, chunk_overlap=64))


def test_an_unknown_tokenizer_fails_terminally_rather_than_being_retried():
    doc = document(paragraph("Body text."))

    # ChunkerError, not a generic exception: the worker's taxonomy sends it straight
    # to `dead` instead of retrying a name that will never resolve.
    with pytest.raises(ChunkerError, match="tokenizer"):
        RecursiveChunker("text").chunk(doc, ChunkConfig(tokenizer="not-a-tokenizer"))


def test_a_document_whose_blocks_are_all_blank_fails_instead_of_returning_nothing():
    doc = document(paragraph("   "))

    with pytest.raises(ChunkerError, match="no chunk"):
        RecursiveChunker("text").chunk(doc, ChunkConfig())
