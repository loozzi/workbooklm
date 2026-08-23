# /src/rag/ingestion/loaders/text_loader.py
"""Plain text and Markdown → ContentBlocks.

`EXTENSION_TO_SOURCE_TYPE` maps `.txt`, `.md` and `.markdown` all onto `text`, which
means this one loader is handed two genuinely different formats. It treats them
differently rather than flattening both into one blob:

- Markdown goes through `loaders/markdown.py`, the same parser the PDF and web
  loaders use, so a `## Heading` produces a `section_path` here too. A README
  ingested as a single paragraph loses exactly the structure that makes a citation
  say *where* in the document the answer was.
- Plain text is split on blank lines and each paragraph is kept **verbatim**. No
  line joining, no whitespace squeezing: a `.txt` is as likely to hold a log
  excerpt, a config sample or an ASCII table as it is to hold prose, and reflowing
  those destroys the only structure they have. Markdown can be reflowed safely
  because its structure is in its markers, not in its line breaks.

Neither path is a "single block with no headings" — the blank-line split alone gives
the chunker boundaries that fall where the author put them instead of at an
arbitrary token count.
"""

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
            # The protocol promises LoaderError and nothing else: a bare OSError
            # escaping here would reach the worker as an unclassified failure and be
            # retried three times over a file that will never appear.
            raise LoaderError(f"Cannot read {metadata.filename}: {exc}") from exc

        text, warnings = _decode(raw, metadata.filename)

        if not text.strip():
            # Fail rather than return zero blocks. An empty document that "succeeds"
            # becomes a source marked `processed` with nothing retrievable in it —
            # the silent data loss a user only discovers as a missing answer.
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
            # No pages: `page_number` stays None on every block, which is what the
            # citation renderer branches on to show a section instead of a page.
            page_count=None,
            warnings=warnings,
        )


def _is_markdown(file_path: Path, metadata: SourceMetadata) -> bool:
    """Whether to parse as Markdown, decided by extension.

    `metadata.filename` is consulted first and `file_path` only as a fallback: the
    worker downloads the object to a temporary file whose name is derived from the
    storage key, so the user's original extension may only survive in the metadata.
    Content sniffing was rejected — a Markdown file with no headings is
    indistinguishable from plain text, and guessing wrong reflows a log file.
    """
    for suffix in (Path(metadata.filename).suffix, file_path.suffix):
        if suffix.lower() in MARKDOWN_SUFFIXES:
            return True
    return False


def _decode(raw: bytes, filename: str) -> tuple[str, list[str]]:
    """UTF-8, with a BOM tolerated and mojibake preferred over a failed ingest.

    `utf-8-sig` first: a BOM written by Notepad or Excel would otherwise arrive as a
    zero-width character glued to the first heading, where it silently defeats the
    heading regex and ends up inside a section_path.

    A file that is not valid UTF-8 at all is decoded with replacement rather than
    rejected. Some of it will be wrong, but a legacy cp1252 export is mostly ASCII
    and mostly useful, and the alternative — failing the source outright — throws
    away the 99% that decoded fine. The damage is recorded as a warning so it is
    visible instead of merely suspected.
    """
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
