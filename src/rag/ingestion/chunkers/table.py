# /src/rag/ingestion/chunkers/table.py

import re
from typing import NamedTuple

import tiktoken

SEPARATOR_RE = re.compile(r"^[\s|:\-]*-[\s|:\-]*$")


class TablePiece(NamedTuple):
    """One piece of a table: its text, and the rows of the source it covers."""

    text: str
    start: int
    end: int


def split_table(text: str, limit: int, encoding: tiktoken.Encoding) -> list[TablePiece]:
    """`text` as pieces of at most `limit` tokens, cut only between rows."""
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
