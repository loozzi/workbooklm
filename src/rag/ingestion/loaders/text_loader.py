# /src/rag/ingestion/loaders/text_loader.py

from pathlib import Path

from rag.ingestion.loaders import markdown
from rag.ingestion.loaders.base import LoaderProtocol
from rag.schemas import BlockType, ContentBlock, LoadedDocument, LoaderError, SourceMetadata

MARKDOWN_SUFFIXES = frozenset({".md", ".markdown"})


class TextLoader(LoaderProtocol):
    """Implements LoaderProtocol for `source_type="text"`."""

    def load(self, file_path: Path, metadata: SourceMetadata) -> LoadedDocument:
        try:
            raw = file_path.read_bytes()
        except OSError as exc:
            raise LoaderError(f"Cannot read {metadata.filename}: {exc}") from exc

        text, warnings = _decode(raw, metadata.filename)

        if not text.strip():
            raise LoaderError(f"{metadata.filename} contains no text")

        if _is_markdown(file_path, metadata):
            blocks = markdown.to_blocks(text)
            title = markdown.first_heading(blocks) or metadata.filename
        else:
            blocks = _plain_text_blocks(text)
            title = metadata.filename

        return LoadedDocument(
            source_id=metadata.source_id,
            blocks=blocks,
            title=title,
            page_count=None,
            warnings=warnings,
        )


def _is_markdown(file_path: Path, metadata: SourceMetadata) -> bool:
    """Whether to parse as Markdown, decided by extension."""
    for suffix in (Path(metadata.filename).suffix, file_path.suffix):
        if suffix.lower() in MARKDOWN_SUFFIXES:
            return True
    return False


def _decode(raw: bytes, filename: str) -> tuple[str, list[str]]:
    """UTF-8, with a BOM tolerated and mojibake preferred over a failed ingest."""
    try:
        return raw.decode("utf-8-sig"), []
    except UnicodeDecodeError:
        return (
            raw.decode("utf-8", errors="replace"),
            [f"{filename}: not valid UTF-8; undecodable bytes were replaced"],
        )


def _plain_text_blocks(text: str) -> list[ContentBlock]:
    """One block per blank-line-separated paragraph, kept as written."""
    return [
        ContentBlock(
            text=paragraph,
            block_type=BlockType.PARAGRAPH,
            page_number=None,
            section_path=[],
            heading_level=None,
        )
        for paragraph in (segment.strip() for segment in markdown.SEGMENT_RE.split(text))
        if paragraph
    ]
