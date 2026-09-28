# /src/rag/ingestion/loaders/__init__.py

from rag.ingestion.loaders.pdf_loader import PdfLoader
from rag.ingestion.loaders.text_loader import TextLoader
from rag.ingestion.loaders.web_loader import WebLoader

__all__ = [
    "PdfLoader",
    "TextLoader",
    "WebLoader",
]
