# /src/rag/ingestion/loaders/pdf_loader.py

from pathlib import Path

import pymupdf
import pymupdf4llm

from rag.ingestion.loaders import markdown
from rag.ingestion.loaders.base import LoaderProtocol
from rag.schemas import ContentBlock, LoadedDocument, LoaderError, SourceMetadata

TABLE_STRATEGY = "lines_strict"


class PdfLoader(LoaderProtocol):
    """Implements LoaderProtocol for `source_type="pdf"`."""

    def __init__(self, table_strategy: str = TABLE_STRATEGY) -> None:
        self._table_strategy = table_strategy

    def load(self, file_path: Path, metadata: SourceMetadata) -> LoadedDocument:
        try:
            document = pymupdf.open(file_path)
        except Exception as exc:
            raise LoaderError(f"Cannot open PDF {metadata.filename}: {exc}") from exc

        try:
            if not document.is_pdf:
                raise LoaderError(f"{metadata.filename} is not a PDF")

            if document.needs_pass:
                raise LoaderError(f"PDF {metadata.filename} is password-protected")

            pages = pymupdf4llm.to_markdown(
                document,
                page_chunks=True,
                show_progress=False,
                table_strategy=self._table_strategy,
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
        section_stack: list[str] = []

        for page in pages:
            page_number = page.get("metadata", {}).get("page_number")
            page_blocks = markdown.to_blocks(
                page.get("text", ""),
                page_number=page_number,
                section_stack=section_stack,
            )

            if not page_blocks:
                warnings.append(f"page {page_number}: no extractable text (scanned?)")
                continue

            blocks.extend(page_blocks)

        return blocks, warnings


def _document_title(
    document: pymupdf.Document, blocks: list[ContentBlock], filename: str
) -> str:
    """Embedded metadata title, else the first heading, else the filename."""
    embedded = (document.metadata or {}).get("title", "").strip()
    if embedded and not embedded.lower().endswith((".docx", ".doc", ".pdf", ".tex")):
        return embedded
    return markdown.first_heading(blocks) or filename
