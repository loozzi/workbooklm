# /tests/unit/rag/test_table_split.py
"""split_table: a pipe table cut only between rows, header repeated on every piece."""

import tiktoken

from rag.ingestion.chunkers.table import split_table

ENCODING = tiktoken.get_encoding("cl100k_base")
HEADER = "| name | value |"
SEPARATOR = "|---|---|"


def table(rows: int) -> str:
    return "\n".join([HEADER, SEPARATOR, *(f"| row{i} | {i * 7} |" for i in range(rows))])


def texts(pieces) -> list[str]:
    return [piece.text for piece in pieces]


def test_a_table_that_fits_is_returned_whole():
    assert texts(split_table(table(3), 200, ENCODING)) == [table(3)]


def test_every_piece_of_an_oversized_table_starts_with_the_header_and_separator():
    pieces = texts(split_table(table(60), 64, ENCODING))

    assert len(pieces) > 1
    for piece in pieces:
        lines = piece.splitlines()
        assert lines[:2] == [HEADER, SEPARATOR]
        assert len(ENCODING.encode(piece)) <= 64


def test_rows_are_never_cut_lost_or_duplicated():
    source_rows = table(60).splitlines()[2:]

    pieces = texts(split_table(table(60), 64, ENCODING))
    rows = [line for piece in pieces for line in piece.splitlines()[2:]]

    assert rows == source_rows


def test_a_row_longer_than_the_budget_is_kept_whole_rather_than_cut():
    long_row = "| " + " ".join(f"w{i}" for i in range(100)) + " | x |"
    text = "\n".join([HEADER, SEPARATOR, "| a | 1 |", long_row, "| b | 2 |"])

    pieces = texts(split_table(text, 32, ENCODING))

    assert any(long_row in piece.splitlines() for piece in pieces)
    assert all(piece.splitlines()[:2] == [HEADER, SEPARATOR] for piece in pieces)


def test_a_table_without_a_separator_does_not_repeat_its_first_data_row():
    text = "\n".join(f"| row{i} | {i} |" for i in range(60))

    pieces = texts(split_table(text, 64, ENCODING))
    rows = [line for piece in pieces for line in piece.splitlines()]

    assert rows == text.splitlines()


def test_each_piece_spans_only_its_own_rows_in_the_source():
    """The repeated header is context, not source the piece covers."""
    text = table(60)

    pieces = split_table(text, 64, ENCODING)

    first_row = text.index("| row0 |")
    assert pieces[0].start == first_row
    assert pieces[-1].end == len(text)
    for piece in pieces:
        covered = text[piece.start : piece.end].splitlines()
        assert covered == piece.text.splitlines()[2:]
    for before, after in zip(pieces, pieces[1:], strict=False):
        assert before.end < after.start
