# /tests/unit/rag/test_text_loader.py

import uuid

import pytest

from rag.ingestion.loaders.text_loader import TextLoader
from rag.schemas import BlockType, LoaderError, SourceMetadata


def metadata(filename: str) -> SourceMetadata:
    return SourceMetadata(source_id=uuid.uuid4(), source_type="text", filename=filename)


def write(tmp_path, name: str, content: bytes | str):
    path = tmp_path / name
    path.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
    return path


def test_markdown_keeps_its_heading_structure(tmp_path):
    path = write(tmp_path, "notes.md", "# Title\n\nIntro text.\n\n## Section\n\nBody text.")

    document = TextLoader().load(path, metadata("notes.md"))

    body = next(b for b in document.blocks if b.text == "Body text.")
    assert body.section_path == ["Title", "Section"]
    # The first heading beats the filename as a title.
    assert document.title == "Title"
    assert document.page_count is None


def test_plain_text_splits_on_blank_lines_and_keeps_lines_intact(tmp_path):
    # A .txt is as likely to be a log excerpt as prose; reflowing it destroys the
    # only structure it has.
    path = write(tmp_path, "log.txt", "line one\nline two\n\nsecond paragraph")

    document = TextLoader().load(path, metadata("log.txt"))

    assert [b.text for b in document.blocks] == ["line one\nline two", "second paragraph"]
    assert all(b.block_type is BlockType.PARAGRAPH for b in document.blocks)
    assert all(b.page_number is None and b.section_path == [] for b in document.blocks)
    assert document.title == "log.txt"


def test_a_markdown_heading_in_a_txt_file_is_not_parsed_as_one(tmp_path):
    path = write(tmp_path, "notes.txt", "# not a heading")

    (block,) = TextLoader().load(path, metadata("notes.txt")).blocks

    assert block.block_type is BlockType.PARAGRAPH
    assert block.text == "# not a heading"


def test_markdown_is_detected_from_the_metadata_when_the_temp_file_has_no_suffix(tmp_path):
    """The worker downloads to a name derived from the storage key, not the upload."""
    path = write(tmp_path, "blob", "# Title\n\nBody.")

    document = TextLoader().load(path, metadata("notes.md"))

    assert document.title == "Title"


def test_a_utf8_bom_does_not_end_up_inside_the_first_heading(tmp_path):
    path = write(tmp_path, "notes.md", "﻿# Title\n\nBody.")

    document = TextLoader().load(path, metadata("notes.md"))

    assert document.title == "Title"


def test_undecodable_bytes_are_replaced_and_warned_about_rather_than_failing(tmp_path):
    path = write(tmp_path, "legacy.txt", b"caf\xe9 is mostly readable")

    document = TextLoader().load(path, metadata("legacy.txt"))

    assert document.blocks
    assert document.warnings and "UTF-8" in document.warnings[0]


def test_an_empty_file_fails_rather_than_producing_zero_blocks(tmp_path):
    path = write(tmp_path, "empty.txt", "   \n\n  ")

    with pytest.raises(LoaderError, match="no text"):
        TextLoader().load(path, metadata("empty.txt"))


def test_an_unreadable_file_raises_loader_error_not_oserror(tmp_path):
    with pytest.raises(LoaderError, match="Cannot read"):
        TextLoader().load(tmp_path / "missing.txt", metadata("missing.txt"))
