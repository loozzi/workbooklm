# /src/rag/ingestion/loaders/pdf_loader.py
"""PDF → ContentBlocks, via pymupdf4llm.

Why pymupdf4llm and not raw PyMuPDF or `unstructured`
-----------------------------------------------------
`unstructured` was rejected first, on weight and speed: it pulls detectron2/ONNX
layout models and, for its high-res strategy, Tesseract and Poppler as system
packages — hundreds of megabytes in the worker image — and its model-based
strategies run inference per page, seconds against milliseconds. Ingestion is the
latency a user waits on after upload.

That leaves raw PyMuPDF versus pymupdf4llm, which is a thin layer over it. Raw
PyMuPDF hands back per-span font sizes and bounding boxes, so you write the layout
analysis yourself: a font-size histogram for heading detection, a gutter heuristic
for two-column reading order, `find_tables()` plus bbox-containment tests so table
cells are not also emitted as loose paragraphs. All of that is doable — and all of
it is code we would then own and tune. pymupdf4llm already does it, using the same
geometry, and does it better in two places that matter:

- Column detection is real column-box analysis (`multi_column.column_boxes`), not a
  single-gutter heuristic, so it handles three columns and ragged layouts. A
  hand-rolled gutter test handles exactly two.
- Paragraph reconstruction joins lines the way a reader reads them, rather than
  emitting each PDF text block separately.

Getting a two-column page's reading order wrong is the single most damaging thing a
loader can do to retrieval quality: the chunks come out grammatical-looking and
meaningless, so nothing downstream reports an error. Preferring the maintained
implementation over ours is worth more than the control we give up.

The cost, stated plainly
------------------------
pymupdf4llm returns markdown, so this module recovers blocks by parsing that
markdown (`#` depth → heading level, a run of `|` rows → a table) rather than by
reading geometry directly. Two consequences worth knowing:

- Body text that genuinely begins with `#` or is full of pipes will be misclassified.
  Rare, and it costs a block's type, not its text.
- The block classification depends on pymupdf4llm's output *format*, which is a
  looser contract than an API. The dependency is pinned, and `_parse_markdown` is
  the one function that would need revisiting on an upgrade.

What is not lost: `page_chunks=True` returns one dict per page, so `page_number`
survives, and heading level survives as `#` depth — which is what `section_path` is
rebuilt from here.
"""

import re
from pathlib import Path

import pymupdf
import pymupdf4llm

from rag.ingestion.loaders.base import LoaderProtocol
from rag.schemas import BlockType, ContentBlock, LoadedDocument, LoaderError, SourceMetadata

# A markdown ATX heading: capture depth and text. pymupdf4llm emits headings bolded
# ("# **Chapter 3**"), so the emphasis markers are stripped separately.
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")

# A pipe-table row. A segment counts as a table when every one of its lines matches,
# which keeps a paragraph that merely contains a pipe from being read as a table.
TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")

# 'lines_strict' only accepts tables drawn with real ruling lines, ignoring vector
# graphics that merely look tabular. The looser strategies find "tables" in figures
# and page furniture, and a false table is worse than a missed one: it captures
# surrounding prose into a grid and destroys the sentence for the embedder.
TABLE_STRATEGY = "lines_strict"


class PdfLoader(LoaderProtocol):
    """Implements LoaderProtocol for `source_type="pdf"`."""

    def __init__(self, table_strategy: str = TABLE_STRATEGY) -> None:
        self._table_strategy = table_strategy

    def load(self, file_path: Path, metadata: SourceMetadata) -> LoadedDocument:
        try:
            document = pymupdf.open(file_path)
        except Exception as exc:  # pymupdf raises a family of types, not one base
            raise LoaderError(f"Cannot open PDF {metadata.filename}: {exc}") from exc

        try:
            # pymupdf.open() sniffs content and will happily parse a text file as a
            # document — the `filetype` argument is only a hint for byte streams and is
            # ignored for a path. The upload path validates by extension alone, so
            # without this check a .docx renamed to .pdf is ingested as garbage text
            # rather than rejected. is_pdf is the flag that actually reports the truth.
            if not document.is_pdf:
                raise LoaderError(f"{metadata.filename} is not a PDF")

            if document.needs_pass:
                # Fail rather than emit an empty document: a password-protected file
                # that "succeeds" with zero chunks is a silent data loss the user
                # only discovers when the answers are missing.
                raise LoaderError(f"PDF {metadata.filename} is password-protected")

            # The Document is opened here rather than handing to_markdown the path,
            # so encryption is checked before parsing and the handle is closed on
            # every exit path. show_progress would write to stdout from inside the
            # engine, which has no business printing.
            pages = pymupdf4llm.to_markdown(
                document,
                page_chunks=True,
                show_progress=False,
                table_strategy=self._table_strategy,
                # Images are dropped: the pipeline embeds text, and OCR of page
                # images is the planned scanned-PDF path (architecture.md §5.1),
                # not something to smuggle in as alt text here.
                ignore_images=True,
                write_images=False,
            )

            blocks, warnings = self._to_blocks(pages)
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

    def _to_blocks(self, pages: list[dict]) -> tuple[list[ContentBlock], list[str]]:
        blocks: list[ContentBlock] = []
        warnings: list[str] = []
        # Section state spans pages: a heading on page 3 still governs page 4.
        section_stack: list[str] = []

        for page in pages:
            page_number = page.get("metadata", {}).get("page_number")
            page_blocks = _parse_markdown(page.get("text", ""))

            if not page_blocks:
                # Almost always a scanned page. Recorded rather than raised: one
                # image page in a 200-page report should not fail the document.
                # OCR fallback (pytesseract) is the planned fix — architecture.md §5.1.
                warnings.append(f"page {page_number}: no extractable text (scanned?)")
                continue

            for block_type, level, text in page_blocks:
                if block_type is BlockType.HEADING:
                    # Truncate to the parent level before pushing: an H2 after an H3
                    # replaces that H3 rather than nesting under it. Markdown depth is
                    # used directly, so a document that skips from # to ### leaves a
                    # gap — harmless, the trail stays in the right order.
                    del section_stack[level - 1 :]
                    section_stack.append(text)

                blocks.append(
                    ContentBlock(
                        text=text,
                        block_type=block_type,
                        page_number=page_number,
                        # A heading's own path includes itself, so a chunk made of the
                        # heading plus its first paragraph is attributed to the section
                        # it opens rather than to the one above it.
                        section_path=list(section_stack),
                        heading_level=level,
                    )
                )

        return blocks, warnings


def _parse_markdown(text: str) -> list[tuple[BlockType, int | None, str]]:
    """Split one page of pymupdf4llm markdown into typed blocks.

    Blank lines are the segment boundary, which is what pymupdf4llm puts between a
    heading, a paragraph and a table. Each segment is then classified by its shape.
    """
    blocks: list[tuple[BlockType, int | None, str]] = []

    for segment in re.split(r"\n\s*\n", text):
        lines = [line for line in segment.splitlines() if line.strip()]
        if not lines:
            continue

        if all(TABLE_ROW_RE.match(line) for line in lines):
            # Kept as markdown rather than parsed into rows: markdown is what
            # survives the trip into an embedding and back out into a prompt. An LLM
            # reads a pipe table; a chunk of [["a","b"],["c","d"]] embeds as
            # punctuation. The whole table is one block so a table chunker can keep
            # it intact.
            blocks.append((BlockType.TABLE, None, "\n".join(line.strip() for line in lines)))
            continue

        heading = HEADING_RE.match(lines[0])
        if heading and len(lines) == 1:
            # Single line only. A '#' opening a multi-line segment is far more likely
            # to be a numbered list item or an issue reference than a heading with
            # body text glued to it.
            title = _clean(heading.group(2))
            if title:
                blocks.append((BlockType.HEADING, len(heading.group(1)), title))
            continue

        body = _clean(" ".join(line.strip() for line in lines))
        if body:
            blocks.append((BlockType.PARAGRAPH, None, body))

    return blocks


def _clean(text: str) -> str:
    """Drop the emphasis markers pymupdf4llm wraps headings in, and squeeze space.

    Only the markers are removed, not the words: '**Chapter 3**' is a typesetting
    fact about the PDF, and leaving the asterisks in would put them in every
    section_path and in the text an embedder sees.
    """
    return re.sub(r"\s+", " ", text.replace("**", "").replace("__", "")).strip()


def _document_title(document: pymupdf.Document, blocks: list[ContentBlock]) -> str | None:
    """Embedded metadata title, falling back to the first heading in the document.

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
