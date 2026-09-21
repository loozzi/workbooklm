# /src/rag/retrieval/sparse_encoder.py

from fastembed import SparseTextEmbedding

from rag.schemas import SparseVector


class SparseEncoder:
    """BM25 term-frequency vectors for the `sparse` slot of a notebook's collection.

    Takes loose parameters rather than Settings, like `EmbeddingService`: `rag/` never
    imports `config`, so `eval/` and a CLI backfill can build one without a Settings
    instance. Reading settings and passing them in belongs to the worker.

    **Why this encoder emits term frequency and not a BM25 score.** BM25 has two
    halves: TF, how often a term occurs *in this chunk*, and IDF, how rare that term
    is *across the collection*. TF is a property of one chunk and can be computed
    alone. IDF is a property of the whole collection and changes every time a source
    is added. An encoder that folded IDF in on the client would invalidate every
    stored vector on each new upload — a 50-source notebook would need a full
    re-encode per `add-url`. `Modifier.IDF` on the collection (§4.2) is Qdrant saying
    "hand me term frequencies; I will apply IDF at query time from the collection
    statistics as they are then". So encoding stays corpus-free, ingest stays
    incremental, and D4's idempotent re-ingest keeps its meaning: re-ingesting one
    source touches no other source's vectors.

    The failure mode worth knowing: if the collection is ever created *without*
    `Modifier.IDF`, nothing raises. Scores silently become raw term frequency, "the"
    outranks everything, and the quality loss reads as "BM25 is bad".

    Changing `language` or `disable_stemmer` is not like changing the modifier — the
    indices are token hashes, so different tokenization means every stored vector must
    be re-indexed. Both belong in an eval result file (`evaluation.md` §8.2) or two
    runs are not comparable.
    """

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
        # Constructing this downloads the model on first use and loads it into memory,
        # which is why the worker builds one encoder per process rather than per job.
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
        """Encode chunk texts for storage — weights are term frequencies.

        Synchronous and CPU-bound (ONNX-free for BM25, but still tokenizing and
        stemming in Python/Rust). Callers inside an event loop run it through
        `asyncio.to_thread`, exactly as `IngestionService` does with loaders and
        chunkers.
        """
        return [
            SparseVector(indices=e.indices.tolist(), values=e.values.tolist())
            for e in self._model.embed(texts)
        ]

    def encode_query(self, text: str) -> SparseVector:
        """Encode a query — every present term gets the same weight.

        Separate from `encode_documents` on purpose, and this is the easiest thing in
        the whole feature to get wrong. Under BM25 + `Modifier.IDF` a *document*
        vector carries term frequency, while a *query* vector only marks which terms
        are present: the query-side weighting is the IDF that Qdrant multiplies in.
        fastembed splits `embed()` from `query_embed()` for that reason. Using
        `embed()` for a query raises nothing — it just skews the scores, and the
        wrong conclusion drawn from it is "BM25 underperforms".
        """
        embedding = next(iter(self._model.query_embed(text)))
        return SparseVector(
            indices=embedding.indices.tolist(),
            values=embedding.values.tolist(),
        )
