# /tests/unit/rag/test_chunk_validation.py
"""`validate_chunk` is the gate between a chunker and embedding (chunk-metadata-contract.md).

`Chunk` has no defaults for the fields required by every source type, so a
genuinely missing required field is already a Pydantic construction error — these
tests are about the fields that are only conditionally required (`page_number` for
pdf, `url` for web) and the invariants Pydantic's types cannot express
(`chunk_index >= 0`, non-empty `text`).
"""

import uuid

import pytest

from rag.ingestion.chunkers.base import rooted_section_path, validate_chunk
from rag.schemas import Chunk, ChunkerError


def make_chunk(**overrides) -> Chunk:
    fields = dict(
        source_id=uuid.uuid4(),
        source_type="text",
        chunk_index=0,
        text="some chunk text",
        section_path=[],
    )
    fields.update(overrides)
    return Chunk(**fields)


def test_a_complete_text_chunk_passes_validation():
    validate_chunk(make_chunk())


def test_a_flat_text_file_with_no_headings_has_a_legitimately_empty_section_path():
    # An empty section_path is a correct fact about a flat .txt file, not an
    # incomplete chunk — the validator must not reject it.
    validate_chunk(make_chunk(source_type="text", section_path=[]))


def test_a_pdf_chunk_without_a_page_number_is_rejected():
    chunk = make_chunk(source_type="pdf", page_number=None)

    with pytest.raises(ChunkerError, match="page_number"):
        validate_chunk(chunk)


def test_a_pdf_chunk_with_a_page_number_passes():
    validate_chunk(make_chunk(source_type="pdf", page_number=3, section_path=["Intro"]))


def test_a_web_chunk_without_a_url_is_rejected():
    chunk = make_chunk(source_type="web", url=None)

    with pytest.raises(ChunkerError, match="url"):
        validate_chunk(chunk)


def test_a_web_chunk_with_a_url_passes():
    validate_chunk(
        make_chunk(source_type="web", url="https://example.com/page", section_path=["Intro"])
    )


def test_a_negative_chunk_index_is_rejected():
    chunk = make_chunk(chunk_index=-1)

    with pytest.raises(ChunkerError, match="chunk_index"):
        validate_chunk(chunk)


def test_blank_text_is_rejected():
    chunk = make_chunk(text="   ")

    with pytest.raises(ChunkerError, match="text"):
        validate_chunk(chunk)


@pytest.mark.parametrize(
    "overrides",
    [
        {"source_type": "pdf", "page_number": 1},
        {"source_type": "web", "url": "https://example.com/page"},
    ],
)
def test_a_pdf_or_web_chunk_with_an_empty_section_path_is_rejected(overrides):
    # pdf/web chunks no heading governs are rooted at the document title, so an
    # empty path means the chunker skipped rooted_section_path.
    with pytest.raises(ChunkerError, match="section_path"):
        validate_chunk(make_chunk(section_path=[], **overrides))


def test_rooting_uses_the_title_only_for_an_empty_pdf_or_web_path():
    assert rooted_section_path([], "pdf", "Report") == ["Report"]
    assert rooted_section_path([], "web", "Page") == ["Page"]
    assert rooted_section_path(["A", "B"], "pdf", "Report") == ["A", "B"]
    assert rooted_section_path([], "text", "notes.txt") == []


@pytest.mark.parametrize(
    ("start", "end"),
    [(0, None), (None, 5), (5, 5), (7, 3), (-1, 4)],
)
def test_a_half_set_or_empty_char_range_is_rejected(start, end):
    with pytest.raises(ChunkerError, match="char"):
        validate_chunk(make_chunk(char_start=start, char_end=end))


def test_a_chunk_without_offsets_still_validates():
    # Points stored before offsets existed validate back into a Chunk with None.
    validate_chunk(make_chunk(char_start=None, char_end=None))
