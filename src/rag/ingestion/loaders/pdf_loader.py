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
  looser contract than an API. The dependency is pinned, and `loaders/markdown.py`
  is the one module that would need revisiting on an upgrade — it is shared with the
  web loader, which reaches Markdown by a different road.

What is not lost: `page_chunks=True` returns one dict per page, so `page_number`
survives, and heading level survives as `#` depth — which is what `section_path` is
rebuilt from here.
"""

from pathlib import Path

import pymupdf
import pymupdf4llm

from rag.ingestion.loaders import markdown
from rag.ingestion.loaders.base import LoaderProtocol
from rag.schemas import ContentBlock, LoadedDocument, LoaderError, SourceMetadata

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
                title=_document_title(document, blocks, metadata.filename),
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
        # Section state spans pages: a heading on page 3 still governs page 4, so one
        # stack is threaded through every page rather than rebuilt per page.
        section_stack: list[str] = []

        for page in pages:
            page_number = page.get("metadata", {}).get("page_number")
            page_blocks = markdown.to_blocks(
                page.get("text", ""),
                page_number=page_number,
                section_stack=section_stack,
            )

            if not page_blocks:
                # Almost always a scanned page. Recorded rather than raised: one
                # image page in a 200-page report should not fail the document.
                # OCR fallback (pytesseract) is the planned fix — architecture.md §5.1.
                warnings.append(f"page {page_number}: no extractable text (scanned?)")
                continue

            blocks.extend(page_blocks)

        return blocks, warnings


def _document_title(
    document: pymupdf.Document, blocks: list[ContentBlock], filename: str
) -> str:
    """Embedded metadata title, else the first heading, else the filename.

    PDF metadata titles are frequently the authoring tool's leftovers
    ("Microsoft Word - draft3.docx"), so an obvious filename echo is discarded in
    favour of what the document's own first heading says.

    The filename is the last resort, as it already is in the text and web loaders,
    because the title is the root `section_path` for content no heading governs
    (chunk-metadata-contract: never empty for pdf). A PDF with no usable metadata
    and no heading at all is exactly the flat document that needs that root most.
    """
    embedded = (document.metadata or {}).get("title", "").strip()
    if embedded and not embedded.lower().endswith((".docx", ".doc", ".pdf", ".tex")):
        return embedded
    return markdown.first_heading(blocks) or filename
