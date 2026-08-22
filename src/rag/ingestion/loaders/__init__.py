# /src/rag/ingestion/loaders/__init__.py

from rag.ingestion.loaders.base import LoaderProtocol
from rag.ingestion.loaders.pdf_loader import PdfLoader

__all__ = ["LoaderProtocol", "PdfLoader"]
