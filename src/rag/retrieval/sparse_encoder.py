# /src/rag/retrieval/sparse_encoder.py

from fastembed import SparseTextEmbedding

from rag.schemas import SparseVector


class SparseEncoder:
    """BM25 term-frequency vectors for the `sparse` slot of a notebook's collection."""

    def __init__(
        self,
        model: str = "Qdrant/bm25",
        language: str = "english",
        disable_stemmer: bool = False,
        cache_dir: str | None = None,
    ) -> None:
        self._model_name = model
        self._language = language
        self._disable_stemmer = disable_stemmer
        self._model = SparseTextEmbedding(
            model_name=model,
            language=language,
            disable_stemmer=disable_stemmer,
            cache_dir=cache_dir,
        )

    @property
    def model_name(self) -> str:
        return self._model_name

    def encode_documents(self, texts: list[str]) -> list[SparseVector]:
        """Encode chunk texts for storage — weights are term frequencies."""
        return [
            SparseVector(indices=e.indices.tolist(), values=e.values.tolist())
            for e in self._model.embed(texts)
        ]

    def encode_query(self, text: str) -> SparseVector:
        """Encode a query — every present term gets the same weight."""
        embedding = next(iter(self._model.query_embed(text)))
        return SparseVector(
            indices=embedding.indices.tolist(),
            values=embedding.values.tolist(),
        )
