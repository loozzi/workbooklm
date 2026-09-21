# /src/rag/ingestion/chunkers/table.py
"""Row-wise splitting for a pipe table that does not fit one chunk.

A helper, not a chunker. `architecture.md` §5.1 once sketched a `TableChunker`
composed with `StructuralChunker`; that composite was dropped (D30) because the
loader has already typed every block, so the one chunker that walks the document
can treat a TABLE block as a unit and call this for the oversized case — with no
question of who owns `chunk_index` or whether a table gets chunked twice.

The input is the pipe Markdown `markdown.parse_segments` keeps a table as: one row
per line, the header on the first line and the `|---|` separator on the second.
"""

import re
from typing import NamedTuple

import tiktoken

# A separator row is nothing but pipes, dashes, colons (alignment) and spaces, with
# at least one dash. Checked rather than assumed: a table the PDF pass rebuilt
# without a header row has no separator, and treating its first data row as a
# header would repeat one arbitrary row of numbers in front of every piece.
SEPARATOR_RE = re.compile(r"^[\s|:\-]*-[\s|:\-]*$")


class TablePiece(NamedTuple):
    """One piece of a table: its text, and the rows of the source it covers.

    `start`/`end` are offsets into the table text that was passed in and span only
    this piece's own rows — the header and separator repeated at the top of piece
    two onwards are context copied from elsewhere, not source this piece covers.
    """

    text: str
    start: int
    end: int


def split_table(text: str, limit: int, encoding: tiktoken.Encoding) -> list[TablePiece]:
    """`text` as pieces of at most `limit` tokens, cut only between rows.

    Every piece starts with the header row and the separator row, because a piece
    without them is a block of values with no column names: it embeds as noise and
    an LLM cannot read it.

    Two cases deliberately exceed `limit` rather than cut inside a row, which would
    produce a line that is no longer a table row at all: a single row longer than
    the budget, and a header too long to leave room for any row. Both are rare in
    real documents, and an over-budget chunk is still embeddable — a half row is
    not readable.
    """
    lines = _lines(text)
    if not lines:
        return []
    whole = TablePiece("\n".join(line for line, _, _ in lines), lines[0][1], lines[-1][2])
    if len(encoding.encode(text)) <= limit:
        return [whole]

    has_header = len(lines) >= 2 and SEPARATOR_RE.match(lines[1][0]) is not None
    header = [line for line, _, _ in lines[:2]] if has_header else []
    rows = lines[len(header) :]
    if not rows:
        return [whole]

    # +1 per line for the newline that joins it; counting rows separately and
    # summing is an estimate that errs by at most a token per BPE merge across a
    # line break, which is why it is "+1" and not "+0".
    header_tokens = sum(len(encoding.encode(line)) + 1 for line in header)
    pieces: list[TablePiece] = []
    buffer: list[tuple[str, int, int]] = []
    used = header_tokens

    for row in rows:
        row_tokens = len(encoding.encode(row[0])) + 1
        if buffer and used + row_tokens > limit:
            pieces.append(_piece(header, buffer))
            buffer, used = [], header_tokens
        buffer.append(row)
        used += row_tokens

    if buffer:
        pieces.append(_piece(header, buffer))

    return pieces


def _lines(text: str) -> list[tuple[str, int, int]]:
    """Non-blank lines, stripped, each with its `[start, end)` in `text`."""
    lines: list[tuple[str, int, int]] = []
    for match in re.finditer(r"[^\n]+", text):
        raw = match.group(0)
        stripped = raw.strip()
        if stripped:
            start = match.start() + len(raw) - len(raw.lstrip())
            lines.append((stripped, start, start + len(stripped)))
    return lines


def _piece(header: list[str], rows: list[tuple[str, int, int]]) -> TablePiece:
    text = "\n".join([*header, *(row for row, _, _ in rows)])
    return TablePiece(text, rows[0][1], rows[-1][2])
