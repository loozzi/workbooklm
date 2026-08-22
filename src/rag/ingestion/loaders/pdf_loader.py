# /src/rag/ingestion/loaders/pdf_loader.py
"""PDF → ContentBlocks, via PyMuPDF.

Why PyMuPDF and not `unstructured`
----------------------------------
`unstructured` produces better structure out of the box — it ships layout models
that label titles, lists and tables for you. It was rejected on three counts:

1. Weight. It pulls detectron2/ONNX layout models and, for its high-res strategy,
   Tesseract and Poppler as system packages. That is hundreds of megabytes in the
   worker image for a Phase-3 feature, and it makes a local `make up` a much larger
   ask than `uv sync`.
2. Speed. Its model-based strategies run one or more inference passes per page —
   seconds per page against PyMuPDF's milliseconds. Ingestion is the latency a user
   actually waits on after upload, and the worker is the cheapest thing to keep
   cheap.
3. Control. PyMuPDF hands back per-span font size, weight and bounding boxes, which
   is exactly the raw material the two hard requirements here need: heading
   detection (font size relative to body text) and two-column reading order
   (x-position relative to the gutter). `unstructured` gives labels but hides the
   geometry, so when its classifier is wrong there is nothing to correct it with.

The trade is real and worth stating: heading detection here is a heuristic over font
sizes, and it will misjudge documents that signal hierarchy by numbering or colour
alone. That is an acceptable failure — it degrades a chunk's `section_path`, it does
not lose text — and the heuristic lives in one function that can be replaced without
touching the protocol.

pymupdf4llm is already a dependency and would have produced markdown in one call,
but it flattens a page to a string: page numbers and the heading/body distinction
are gone by the time you have the output. Blocks are the whole point here.
"""

import re
from pathlib import Path

import pymupdf

from rag.schemas import BlockType, ContentBlock, LoadedDocument, LoaderError, SourceMetadata

# A block is a heading if its dominant font is this much larger than body text. 1.15
# rather than something tighter because PDF body text is rarely uniform — captions
# and footnotes sit just below it, and subheads often sit only a point or two above.
DEFAULT_HEADING_SCALE = 1.15

# A run of text longer than this is prose no matter how large its font (drop caps,
# pull quotes, a title page set entirely in 18pt).
MAX_HEADING_CHARS = 160

# Fraction of the page width around the centre line that counts as the gutter. A
# block overlapping it is treated as spanning both columns rather than belonging to
# one — that is what a paper's title and its full-width figures look like.
GUTTER_FRACTION = 0.02


class PdfLoader:
    """Implements LoaderProtocol for `source_type="pdf"`."""

    def __init__(self, heading_scale: float = DEFAULT_HEADING_SCALE) -> None:
        self._heading_scale = heading_scale

    def load(self, file_path: Path, metadata: SourceMetadata) -> LoadedDocument:
        try:
            document = pymupdf.open(file_path)
        except Exception as exc:  # pymupdf raises a family of types, not one base
            raise LoaderError(f"Cannot open PDF {metadata.filename}: {exc}") from exc

        try:
            if document.needs_pass:
                # Fail rather than emit an empty document: a password-protected file
                # that "succeeds" with zero chunks is a silent data loss the user
                # only discovers when the answers are missing.
                raise LoaderError(f"PDF {metadata.filename} is password-protected")

            body_size, heading_sizes = self._measure_fonts(document)
            blocks, warnings = self._extract(document, body_size, heading_sizes)

            return LoadedDocument(
                source_id=metadata.source_id,
                blocks=blocks,
                title=_document_title(document, blocks),
                page_count=document.page_count,
                warnings=warnings,
            )
        except LoaderError:
            raise
        except Exception as exc:
            raise LoaderError(f"Failed to parse PDF {metadata.filename}: {exc}") from exc
        finally:
            document.close()

    # -- pass 1 -------------------------------------------------------------

    def _measure_fonts(self, document: pymupdf.Document) -> tuple[float, list[float]]:
        """Find the body font size, and the heading sizes ranked above it.

        Two passes over the file rather than one, holding only a histogram between
        them: "is this a heading" is relative to the *document's* body text, which is
        not known until every page has been seen, and keeping every page's text dict
        in memory to avoid the re-parse would be hundreds of megabytes on a large
        file to save milliseconds on a fast one.

        Body size is the size that covers the most characters, not the most spans —
        a document with many short headings would otherwise elect a heading size as
        its body.
        """
        chars_by_size: dict[float, int] = {}
        for page in document:
            for span in _spans(page):
                size = round(span["size"], 1)
                chars_by_size[size] = chars_by_size.get(size, 0) + len(span["text"].strip())

        if not chars_by_size:
            return 0.0, []

        body_size = max(chars_by_size, key=lambda size: chars_by_size[size])
        # Descending, so index 0 becomes heading_level 1: the largest size in the
        # document is its H1 whatever its absolute value, which keeps levels stable
        # across a 9pt conference paper and a 14pt report.
        heading_sizes = sorted(
            (size for size in chars_by_size if size >= body_size * self._heading_scale),
            reverse=True,
        )
        return body_size, heading_sizes

    # -- pass 2 -------------------------------------------------------------

    def _extract(
        self,
        document: pymupdf.Document,
        body_size: float,
        heading_sizes: list[float],
    ) -> tuple[list[ContentBlock], list[str]]:
        blocks: list[ContentBlock] = []
        warnings: list[str] = []
        # Section state spans pages: a heading on page 3 still governs page 4.
        section_stack: list[str] = []

        for page_index, page in enumerate(document):
            page_number = page_index + 1
            tables, table_warning = _find_tables(page)
            if table_warning:
                warnings.append(table_warning)
            table_bboxes = [bbox for bbox, _ in tables]

            # Text and tables are ordered together in one pass rather than merged by
            # y afterwards. A second sort by position would undo exactly what
            # _reading_order computed and put a two-column page back into
            # line-interleaved order — and it would also date every table's
            # section_path to the end of the page instead of to where it sits.
            items: list[dict] = [
                block
                for block in page.get_text("dict")["blocks"]
                if block.get("type") == 0 and not _inside_any(block["bbox"], table_bboxes)
            ]
            items += [{"bbox": bbox, "table_markdown": markdown} for bbox, markdown in tables]

            page_had_content = False
            for item in _reading_order(items, page.rect.width):
                if "table_markdown" in item:
                    page_had_content = True
                    blocks.append(
                        ContentBlock(
                            text=item["table_markdown"],
                            block_type=BlockType.TABLE,
                            page_number=page_number,
                            section_path=list(section_stack),
                        )
                    )
                    continue

                text = _block_text(item)
                if not text:
                    continue
                page_had_content = True
                size = _dominant_size(item)
                level = _heading_level(text, size, body_size, heading_sizes, self._heading_scale)

                if level is not None:
                    # Truncate to the parent level before pushing: an H2 after an H3
                    # replaces that H3 rather than nesting under it.
                    del section_stack[level - 1 :]
                    section_stack.append(text)
                    # A heading's own path includes itself, so a chunk made of the
                    # heading plus its first paragraph is attributed to the section
                    # it opens rather than to the one above it.
                    block_type = BlockType.HEADING
                else:
                    block_type = BlockType.PARAGRAPH

                blocks.append(
                    ContentBlock(
                        text=text,
                        block_type=block_type,
                        page_number=page_number,
                        section_path=list(section_stack),
                        heading_level=level,
                    )
                )

            if not page_had_content:
                # Almost always a scanned page. Recorded rather than raised: one
                # image page in a 200-page report should not fail the document.
                # OCR fallback (pytesseract) is the planned fix — architecture.md §5.1.
                warnings.append(f"page {page_number}: no extractable text (scanned?)")

        return blocks, warnings


# ---------------------------------------------------------------------------
# Layout helpers
# ---------------------------------------------------------------------------


def _spans(page: pymupdf.Page):
    for block in page.get_text("dict")["blocks"]:
        if block.get("type") != 0:  # 0 = text, 1 = image
            continue
        for line in block["lines"]:
            yield from line["spans"]


def _reading_order(blocks: list[dict], page_width: float) -> list[dict]:
    """Sort blocks the way a human reads them, handling two-column layouts.

    PyMuPDF's own `sort=True` orders by (y, x), which on a two-column page zips the
    columns together line by line and produces text that is grammatical nonsense —
    the single most damaging thing a loader can do to retrieval quality, because the
    chunks look plausible and are meaningless.

    The fix uses the geometry PyMuPDF exposes: a block lying wholly left or wholly
    right of the centre gutter belongs to that column, and a block straddling the
    gutter (title, abstract, full-width figure) is a band separator. Read each band's
    left column top-to-bottom, then its right column, then move past the separator.
    Only two columns are handled — three-column layouts are rare enough in the
    document types this system ingests that the extra generality is not yet earned.
    """
    if not blocks:
        return []

    middle = page_width / 2
    tolerance = page_width * GUTTER_FRACTION

    def column_of(block: dict) -> int:
        x0, _, x1, _ = block["bbox"]
        if x1 <= middle + tolerance:
            return 0  # left
        if x0 >= middle - tolerance:
            return 1  # right
        return -1  # spans the gutter

    columns = [column_of(block) for block in blocks]
    if 1 not in columns:
        # Single column (or everything is full-width): plain top-to-bottom.
        return sorted(blocks, key=lambda block: (block["bbox"][1], block["bbox"][0]))

    band = 0
    keyed: list[tuple[tuple[int, int, float], dict]] = []
    for block, column in sorted(
        zip(blocks, columns, strict=True), key=lambda pair: pair[0]["bbox"][1]
    ):
        if column == -1:
            band += 1
            keyed.append(((band, -1, block["bbox"][1]), block))
            band += 1  # everything after the separator starts a new band
        else:
            keyed.append(((band, column, block["bbox"][1]), block))

    return [block for _, block in sorted(keyed, key=lambda pair: pair[0])]


def _find_tables(page: pymupdf.Page) -> tuple[list[tuple[tuple, str]], str | None]:
    """Tables on the page as (bbox, markdown), plus a warning if detection failed.

    Markdown rather than a nested list because that is what survives the trip into an
    embedding and back out into a prompt: an LLM reads a pipe table, and a chunk of
    `[["a","b"],["c","d"]]` embeds as punctuation.

    `find_tables` is a heuristic over ruling lines and whitespace and can raise on
    malformed page content. A failure degrades the page to plain text — the numbers
    are still extracted as paragraphs, just without the row/column relationship —
    which is far better than failing an otherwise fine 300-page document.
    """
    try:
        found = page.find_tables()
    except Exception as exc:
        return [], f"page {page.number + 1}: table detection failed ({exc})"

    tables: list[tuple[tuple, str]] = []
    for table in found.tables:
        try:
            markdown = table.to_markdown().strip()
        except Exception:
            continue
        if markdown:
            tables.append((tuple(table.bbox), markdown))
    return tables, None


def _inside_any(bbox: tuple, table_bboxes: list[tuple]) -> bool:
    """Whether a text block sits inside a detected table.

    Without this every cell is emitted twice — once as loose paragraph text and once
    inside the table markdown — which doubles the embedding bill and lets a retriever
    return the same fact twice as if it were two sources.
    """
    x0, y0, x1, y1 = bbox
    for tx0, ty0, tx1, ty1 in table_bboxes:
        # Centre-point containment, not full containment: PyMuPDF's table bbox is
        # drawn on the ruling lines, so a cell's text often overhangs it by a hair.
        if tx0 <= (x0 + x1) / 2 <= tx1 and ty0 <= (y0 + y1) / 2 <= ty1:
            return True
    return False


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------


def _block_text(block: dict) -> str:
    """Join a block's lines back into a paragraph.

    Lines are joined with a space, not a newline: a PDF line break is a typesetting
    artefact of the column width, and preserving it would push those breaks into the
    embedded text where they weaken the match against a query written as prose.
    Words hyphenated across a line break are rejoined.
    """
    lines: list[str] = []
    for line in block.get("lines", []):
        text = "".join(span["text"] for span in line["spans"]).strip()
        if text:
            lines.append(text)

    joined = ""
    for line in lines:
        if not joined:
            joined = line
        elif joined.endswith("-"):
            joined = joined[:-1] + line
        else:
            joined = f"{joined} {line}"
    return re.sub(r"\s+", " ", joined).strip()


def _dominant_size(block: dict) -> float:
    """The font size covering the most characters in the block."""
    chars_by_size: dict[float, int] = {}
    for line in block.get("lines", []):
        for span in line["spans"]:
            size = round(span["size"], 1)
            chars_by_size[size] = chars_by_size.get(size, 0) + len(span["text"].strip())
    if not chars_by_size:
        return 0.0
    return max(chars_by_size, key=lambda size: chars_by_size[size])


def _heading_level(
    text: str,
    size: float,
    body_size: float,
    heading_sizes: list[float],
    heading_scale: float,
) -> int | None:
    """The heading level of a block, or None if it is body text.

    Length is checked before size: the reliable signal that something is *not* a
    heading is that it is a paragraph, and a title page set in 18pt would otherwise
    turn its every line into an H1 and poison `section_path` for the whole document.
    """
    if not text or len(text) > MAX_HEADING_CHARS:
        return None
    if body_size <= 0 or size < body_size * heading_scale:
        return None
    try:
        return heading_sizes.index(size) + 1
    except ValueError:
        # Size cleared the scale threshold but is absent from the ranked list (it
        # rounded differently here than in pass 1). Nearest rank rather than dropping
        # the heading: a slightly wrong level beats a lost section boundary.
        return next(
            (index + 1 for index, ranked in enumerate(heading_sizes) if size >= ranked),
            len(heading_sizes) or 1,
        )


def _document_title(document: pymupdf.Document, blocks: list[ContentBlock]) -> str | None:
    """Embedded metadata title, falling back to the first top-level heading.

    PDF metadata titles are frequently the authoring tool's leftovers
    ("Microsoft Word - draft3.docx"), so an obvious filename echo is discarded in
    favour of what the document's own first heading says.
    """
    embedded = (document.metadata or {}).get("title", "").strip()
    if embedded and not embedded.lower().endswith((".docx", ".doc", ".pdf", ".tex")):
        return embedded
    return next(
        (block.text for block in blocks if block.block_type is BlockType.HEADING),
        None,
    )
