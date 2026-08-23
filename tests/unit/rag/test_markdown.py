# /tests/unit/rag/test_markdown.py
"""The parser three loaders share, tested once here rather than three times."""

from rag.ingestion.loaders import markdown
from rag.schemas import BlockType


def test_heading_trail_truncates_to_the_parent_level():
    blocks = markdown.to_blocks("# A\n\ntext one\n\n## B\n\ntext two\n\n# C\n\ntext three")

    paths = {block.text: block.section_path for block in blocks}
    assert paths["text one"] == ["A"]
    assert paths["text two"] == ["A", "B"]
    # An H1 after an H2 replaces the whole trail rather than nesting under it.
    assert paths["text three"] == ["C"]


def test_a_heading_owns_its_own_section_path():
    (heading,) = markdown.to_blocks("## Details")

    assert heading.block_type is BlockType.HEADING
    assert heading.heading_level == 2
    # Not [] — a chunk of the heading plus its first paragraph belongs to the
    # section the heading opens, not the one above it.
    assert heading.section_path == ["Details"]


def test_a_run_of_pipe_rows_is_one_table_block():
    (block,) = markdown.to_blocks("| a | b |\n| c | d |")

    assert block.block_type is BlockType.TABLE
    assert block.text == "| a | b |\n| c | d |"


def test_a_paragraph_containing_a_pipe_is_not_a_table():
    (block,) = markdown.to_blocks("costs are 3 | 4 per unit and rising")

    assert block.block_type is BlockType.PARAGRAPH


def test_a_hash_line_with_body_glued_to_it_is_not_a_heading():
    # Far more likely a numbered list item or an issue reference than a heading.
    (block,) = markdown.to_blocks("#42 was closed\nby the maintainer")

    assert block.block_type is BlockType.PARAGRAPH


def test_emphasis_markers_are_stripped_from_headings():
    (heading,) = markdown.to_blocks("# **Chapter 3**")

    assert heading.text == "Chapter 3"


def test_the_section_stack_survives_across_calls():
    """The PDF loader parses one page at a time; a heading on page 3 governs page 4."""
    stack: list[str] = []
    markdown.to_blocks("# A", page_number=1, section_stack=stack)
    (block,) = markdown.to_blocks("body on the next page", page_number=2, section_stack=stack)

    assert block.section_path == ["A"]
    assert block.page_number == 2


def test_a_sphinx_permalink_anchor_does_not_reach_the_section_path():
    """Sphinx and MkDocs append '¶' to every heading; it would land in every payload."""
    blocks = markdown.to_blocks("## Awaitables¶\n\nBody text.")

    assert blocks[0].text == "Awaitables"
    assert blocks[1].section_path == ["Awaitables"]


def test_a_pilcrow_inside_a_sentence_is_left_alone():
    (block,) = markdown.to_blocks("The ¶ mark denotes a paragraph in proofreading.")

    assert "¶" in block.text
