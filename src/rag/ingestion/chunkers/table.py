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

import tiktoken

# A separator row is nothing but pipes, dashes, colons (alignment) and spaces, with
# at least one dash. Checked rather than assumed: a table the PDF pass rebuilt
# without a header row has no separator, and treating its first data row as a
# header would repeat one arbitrary row of numbers in front of every piece.
SEPARATOR_RE = re.compile(r"^[\s|:\-]*-[\s|:\-]*$")


def split_table(text: str, limit: int, encoding: tiktoken.Encoding) -> list[str]:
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
    lines = [line for line in (raw.strip() for raw in text.splitlines()) if line]
    if not lines:
        return []
    if len(encoding.encode(text)) <= limit:
        return ["\n".join(lines)]

    has_header = len(lines) >= 2 and SEPARATOR_RE.match(lines[1]) is not None
    header = lines[:2] if has_header else []
    rows = lines[len(header) :]
    if not rows:
        return ["\n".join(lines)]

    # +1 per line for the newline that joins it; counting rows separately and
    # summing is an estimate that errs by at most a token per BPE merge across a
    # line break, which is why it is "+1" and not "+0".
    header_tokens = sum(len(encoding.encode(line)) + 1 for line in header)
    pieces: list[str] = []
    buffer: list[str] = []
    used = header_tokens

    for row in rows:
        row_tokens = len(encoding.encode(row)) + 1
        if buffer and used + row_tokens > limit:
            pieces.append("\n".join([*header, *buffer]))
            buffer, used = [], header_tokens
        buffer.append(row)
        used += row_tokens

    if buffer:
        pieces.append("\n".join([*header, *buffer]))

    return pieces
