# /src/config.py

from functools import lru_cache
from typing import Literal
from urllib.parse import quote_plus

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _blank_to_none(value: str | None) -> str | None:
    """An empty key in .env means "absent", not an empty string."""
    return value or None


# Named once because it types both `LoggingSettings.level` and every value of
# `library_levels`: a typo in either is a boot-time error rather than a logger that
# silently keeps its default level.
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


class DatabaseSettings(BaseModel):
    host: str = "localhost"
    port: int = 5432
    user: str = "workbooklm"
    password: str = "workbooklm"
    name: str = "workbooklm"
    driver: str = "postgresql+asyncpg"
    pool_size: int = 10
    echo: bool = False

    @property
    def dsn(self) -> str:
        credentials = f"{quote_plus(self.user)}:{quote_plus(self.password)}"
        return f"{self.driver}://{credentials}@{self.host}:{self.port}/{self.name}"


class QueueSettings(BaseModel):
    """Redis, named after its only role here: the transport for the ARQ job queue."""


    host: str = "localhost"
    port: int = 6379
    db: int = 0
    password: str | None = None

    max_tries: int = 3
    retry_delay_seconds: int = 5
    # Generous on purpose. An ingest is a download, a parse and a batch of embedding
    # calls over a document that may be hundreds of pages, and ARQ enforces this by
    # *cancelling* the task — which raises CancelledError, not Exception, so it walks
    # straight past the worker's error taxonomy and leaves the source stuck in
    # `processing` (the one outcome job-status-tracking.md §5 forbids). The worker
    # therefore stops itself a little earlier (`_deadline_seconds`), so running out
    # is a retried TimeoutError rather than a cancellation. Still size this above
    # real work: a CPU-only embedder over a long web page can take minutes.
    job_timeout_seconds: int = 300

    @property
    def dsn(self) -> str:
        credentials = f":{quote_plus(self.password)}@" if self.password else ""
        return f"redis://{credentials}{self.host}:{self.port}/{self.db}"


class QdrantSettings(BaseModel):
    host: str = "localhost"
    port: int = 6333
    grpc_port: int = 6334
    use_tls: bool = False
    api_key: str | None = None
    collection_prefix: str = "notebook_"

    _api_key_blank = field_validator("api_key", mode="before")(_blank_to_none)

    @property
    def url(self) -> str:
        return f"{'https' if self.use_tls else 'http'}://{self.host}:{self.port}"


class StorageSettings(BaseModel):
    """Object storage speaking the S3 protocol: MinIO in dev, real S3 in prod.

    A blank `endpoint` means no custom endpoint — boto3 builds AWS S3's default
    URL for the region itself. With an endpoint set, path-style addressing is
    turned on: MinIO requires it and AWS ignores it.

    Blank access_key/secret_key fall back to boto3's default credential chain
    (AWS_* env vars, ~/.aws, IAM role) — the normal path in production.
    """

    endpoint: str | None = None
    access_key: str | None = "minioadmin"
    secret_key: str | None = "minioadmin"
    bucket: str = "workbooklm-uploads"
    region: str = "us-east-1"
    presign_expires: int = 3600

    _endpoint_blank = field_validator("endpoint", mode="before")(_blank_to_none)
    _access_key_blank = field_validator("access_key", mode="before")(_blank_to_none)
    _secret_key_blank = field_validator("secret_key", mode="before")(_blank_to_none)


EmbeddingProvider = Literal["ollama", "openai", "cloudflare"]

# The model a provider runs when `WORKBOOKLM_EMBEDDING__MODEL` is left blank. With
# this and `EMBEDDING_DIMENSIONS`, switching provider is one line of .env — the
# credentials for every provider can sit configured side by side (see
# `EmbeddingSettings`), and only `PROVIDER` decides which one is live.
DEFAULT_EMBEDDING_MODELS: dict[str, str] = {
    "ollama": "qwen3-embedding:0.6b",
    "openai": "text-embedding-3-small",
    "cloudflare": "@cf/baai/bge-m3",
}

# Native output width per (provider, model). Keyed by provider as well as model
# because the same weights under two providers are not guaranteed to be the same
# vectors (quantization, pooling), and the table should not pretend otherwise.
#
# A model missing from here must be given `WORKBOOKLM_EMBEDDING__DIMENSIONS`
# explicitly — boot refuses to guess, because a wrong number surfaces only on the
# first ingest, as a dimension-mismatch error from `EmbeddingService`. Bare
# `qwen3-embedding` is left out on purpose: which size Ollama's `latest` tag points
# at is Ollama's decision, not a fact this table can pin.
EMBEDDING_DIMENSIONS: dict[tuple[str, str], int] = {
    ("ollama", "qwen3-embedding:0.6b"): 1024,
    ("ollama", "qwen3-embedding:4b"): 2560,
    ("ollama", "qwen3-embedding:8b"): 4096,
    ("ollama", "bge-m3"): 1024,
    ("ollama", "nomic-embed-text"): 768,
    ("ollama", "mxbai-embed-large"): 1024,
    ("openai", "text-embedding-3-small"): 1536,
    ("openai", "text-embedding-3-large"): 3072,
    ("openai", "text-embedding-ada-002"): 1536,
    ("cloudflare", "@cf/baai/bge-m3"): 1024,
    ("cloudflare", "@cf/baai/bge-large-en-v1.5"): 1024,
    ("cloudflare", "@cf/baai/bge-base-en-v1.5"): 768,
    ("cloudflare", "@cf/baai/bge-small-en-v1.5"): 384,
}


class OllamaEmbeddingSettings(BaseModel):
    base_url: str = "http://localhost:11434"


class OpenAIEmbeddingSettings(BaseModel):
    api_key: str | None = None
    # Blank means api.openai.com. Set it to aim the OpenAI client at any
    # OpenAI-compatible embeddings endpoint.
    base_url: str | None = None

    _api_key_blank = field_validator("api_key", mode="before")(_blank_to_none)
    _base_url_blank = field_validator("base_url", mode="before")(_blank_to_none)


class CloudflareEmbeddingSettings(BaseModel):
    """Workers AI. The token needs the "Workers AI: Read" permission on the account."""

    account_id: str | None = None
    api_token: str | None = None
    base_url: str = "https://api.cloudflare.com/client/v4"

    _account_id_blank = field_validator("account_id", mode="before")(_blank_to_none)
    _api_token_blank = field_validator("api_token", mode="before")(_blank_to_none)


class EmbeddingSettings(BaseModel):
    """The dense embedder: which provider is live, and every provider's credentials.

    One block per provider rather than one shared `base_url`/`api_key` pair, so that
    switching is `WORKBOOKLM_EMBEDDING__PROVIDER=cloudflare` and nothing else: the
    Ollama URL and the Cloudflare token do not have to be swapped in and out of the
    same two variables. `model` and `dimensions` fall back to the tables above when
    blank, so they need setting only for a model the tables do not know.

    Switching model changes the vector space, so everything already ingested has to
    be re-embedded — `VectorStore` keeps one collection per notebook *per embedding*
    (`embedding_fingerprint`), which turns a mismatch into an empty collection rather
    than silently wrong neighbours, and `scripts/reembed_cli.py` re-enqueues the
    sources.

    `extra="forbid"` because the flat `WORKBOOKLM_EMBEDDING__BASE_URL` / `__API_KEY`
    this class used to have would otherwise be ignored without a word, and a key
    that silently stops working is worse than a boot error naming it.
    """

    model_config = ConfigDict(extra="forbid")

    provider: EmbeddingProvider = "ollama"
    model: str = ""
    dimensions: int = 0

    ollama: OllamaEmbeddingSettings = Field(default_factory=OllamaEmbeddingSettings)
    openai: OpenAIEmbeddingSettings = Field(default_factory=OpenAIEmbeddingSettings)
    cloudflare: CloudflareEmbeddingSettings = Field(default_factory=CloudflareEmbeddingSettings)

    @model_validator(mode="before")
    @classmethod
    def _fill_model_and_dimensions(cls, data: object) -> object:
        """Resolve a blank `model` / `dimensions` from the provider tables.

        `mode="before"` because the settings are frozen: an after-validator cannot
        assign, and resolving here means every reader sees plain `str` and `int` —
        `settings.embedding.dimensions` is used in five places that should not each
        re-derive it.
        """
        if not isinstance(data, dict):
            return data
        data = dict(data)
        provider = data.get("provider") or "ollama"
        model = data.get("model") or DEFAULT_EMBEDDING_MODELS.get(provider, "")
        data["model"] = model
        if not data.get("dimensions"):
            known = EMBEDDING_DIMENSIONS.get((provider, model))
            if known is None:
                raise ValueError(
                    f"embedding model {provider}/{model!r} has no known dimension; set "
                    "WORKBOOKLM_EMBEDDING__DIMENSIONS or add it to EMBEDDING_DIMENSIONS"
                )
            data["dimensions"] = known
        return data

    @model_validator(mode="after")
    def _require_active_credentials(self) -> "EmbeddingSettings":
        """Fail at boot, not on the first ingest, when the live provider cannot work.

        Only the active provider is checked: credentials for the others are allowed
        to be blank, which is what lets them sit in .env unused.
        """
        if self.provider == "cloudflare" and not (
            self.cloudflare.account_id and self.cloudflare.api_token
        ):
            raise ValueError(
                "embedding.provider=cloudflare needs WORKBOOKLM_EMBEDDING__CLOUDFLARE__ACCOUNT_ID "
                "and WORKBOOKLM_EMBEDDING__CLOUDFLARE__API_TOKEN"
            )
        return self

    # The active provider's connection details, flattened into the loose parameters
    # `EmbeddingService` takes. Properties rather than fields so they cannot drift
    # from the provider blocks, and so every entry point maps them identically.

    @property
    def base_url(self) -> str | None:
        match self.provider:
            case "ollama":
                return self.ollama.base_url
            case "openai":
                return self.openai.base_url
            case "cloudflare":
                return self.cloudflare.base_url

    @property
    def api_key(self) -> str | None:
        match self.provider:
            case "ollama":
                return None
            case "openai":
                return self.openai.api_key
            case "cloudflare":
                return self.cloudflare.api_token

    @property
    def account_id(self) -> str | None:
        return self.cloudflare.account_id if self.provider == "cloudflare" else None


class SparseEmbeddingSettings(BaseModel):
    """BM25 sparse vectors, the second leg of hybrid retrieval (§4.2).

    Separate from EmbeddingSettings rather than four more fields on it: BM25 runs
    locally and statistically, so provider, base_url, api_key and dimensions are all
    meaningless for it — a sparse vector has no fixed width. What it has instead is a
    tokenizer, and that is what these knobs are.

    `language` and `disable_stemmer` are stemmer and stopword choices. They are the
    right defaults for an English corpus and the wrong ones for a Vietnamese one,
    where an English stemmer truncates incorrectly and the stopword list matches
    nothing — `disable_stemmer = True` is the safer setting for a mixed corpus, since
    unstemmed BM25 still does what sparse is best at: exact matches on names, error
    codes and identifiers. Changing either invalidates every stored sparse vector
    (the indices are token hashes), so it means a re-ingest, not a restart.
    """

    enabled: bool = True
    model: str = "Qdrant/bm25"
    language: str = "english"
    disable_stemmer: bool = False
    # Where fastembed keeps the downloaded model. None leaves it to fastembed's
    # default; a container that rebuilds often wants this on a mounted volume so the
    # first ingest after every rebuild does not re-download.
    cache_dir: str | None = None

    _cache_dir_blank = field_validator("cache_dir", mode="before")(_blank_to_none)


class LLMSettings(BaseModel):
    provider: Literal["openai", "ollama", "gemini"] = "openai"
    base_url: str | None = "https://api.openai.com/v1"
    model: str = "gpt-4o"
    api_key: str | None = None
    temperature: float = 0.0
    max_tokens: int = 4096

    _api_key_blank = field_validator("api_key", mode="before")(_blank_to_none)


class ChatSettings(BaseModel):
    """The chat gateway's own knobs.

    `thread_ttl_seconds` is how long a finished thread stays readable in Redis. It
    bounds what a client can recover after a disconnect — long enough to survive a
    tunnel, a lock screen or a redeploy, short enough that abandoned threads leave on
    their own. The transcript itself is in Postgres and is not affected by it.
    """

    thread_ttl_seconds: int = Field(default=3600, ge=60)
    # How long shutdown waits for in-flight answers before cancelling them. Short
    # enough not to hold a deploy up, long enough that an answer already streaming
    # usually lands.
    shutdown_grace_seconds: float = Field(default=5.0, ge=0)
    # How long Stop waits for a run to wind up before cancelling it outright. The
    # cooperative path keeps the partial answer; the cancel loses it, so this is the
    # fallback, not the mechanism.
    stop_grace_seconds: float = Field(default=5.0, ge=0)
    engine: Literal["rag", "agent"] = "rag"


class AgentSettings(BaseModel):
    """Knobs for the agent answer engine.

    `max_steps` is how many times the agent can call a tool before it must return an
    answer. A single step is a single tool call, not a single subagent call: a
    subagent is a black box that can run multiple steps internally, and its own
    `max_steps` is independent of the top-level one.
    """

    max_searches: int = Field(default=3, ge=1)
    # LangGraph steps per run, a safety net rather than a budget (tripping it is an
    # `error` event). One search and an answer already take 5 steps — model, tools,
    # model, plus the middleware nodes — so a single-digit limit fails every run.
    recursion_limit: int = Field(default=25, ge=5)
    context_token_budget: int = Field(default=6000, ge=1000)
    subagents_enabled: bool = Field(default=False)


class SuggestionSettings(BaseModel):
    """Suggested questions: chips after an answer, and a notebook's opening questions.

    A count of 0 turns that half off — no call, no chips. Follow-ups cost one small
    call per answer; starters one call per change to a notebook's set of sources.

    `starter_debounce_seconds` is how long the worker waits after an ingest before
    regenerating starters. Uploading ten files finishes ten ingests in a burst, and
    the job checks the notebook's current fingerprint when it *runs*, so a short
    delay turns the burst into one generation instead of ten.
    """

    followup_count: int = Field(default=3, ge=0, le=6)
    starter_count: int = Field(default=5, ge=0, le=10)
    # What the starter prompt reads: the first chunks of each source (a document's
    # opening is where it says what it is about), for at most this many sources.
    starter_chunks_per_source: int = Field(default=3, ge=1, le=10)
    starter_max_sources: int = Field(default=12, ge=1, le=50)
    starter_debounce_seconds: float = Field(default=15.0, ge=0)


class AuthSettings(BaseModel):
    """Identity is delegated to Firebase; permission is decided here.

    `enabled = False` runs every request as a synthetic local user, so
    `docker compose up` yields a working system with no Firebase project. That
    local user is an admin — a single-user local stack with no administrator
    cannot reach /admin/* to look at itself. Both it and `provider = "dev"` are
    refused when the environment is production; see Settings._reject_dev_auth_in_production.
    """

    enabled: bool = True
    provider: Literal["firebase", "dev"] = "firebase"
    firebase_project_id: str | None = None
    firebase_credentials_path: str | None = None
    bootstrap_admin_emails: list[str] = Field(default_factory=list)
    last_seen_throttle_seconds: int = 300
    admin_audit_enabled: bool = True

    _project_id_blank = field_validator("firebase_project_id", mode="before")(_blank_to_none)
    _credentials_blank = field_validator("firebase_credentials_path", mode="before")(
        _blank_to_none
    )

    @field_validator("bootstrap_admin_emails", mode="before")
    @classmethod
    def _split_and_normalize(cls, value: object) -> object:
        """Accept "a@x.com, b@y.com" as well as a JSON list — a .env holds strings.

        Lowercased because this list is compared against a token's email claim, and
        a promotion to admin must not turn on the caller's shift key.
        """
        if isinstance(value, str):
            value = [part for part in value.split(",")]
        if isinstance(value, list):
            return [str(item).strip().lower() for item in value if str(item).strip()]
        return value


class IngestionSettings(BaseModel):
    """
    Settings for the ingestion of source documents into the system. These settings
    control the maximum file size and the maximum number of sources that can be
    ingested into a single notebook.
    """

    max_file_size_mb: int = 50
    max_sources_per_notebook: int = 50

    # Which SourceType codes an *upload* may produce. This narrows what the code
    # already supports; it cannot widen it. The formats themselves — and the map
    # from a filename to one of them — live beside SourceType in models/source.py,
    # because accepting an extension is only meaningful if a loader exists to read
    # it, and that is a fact about the code rather than a knob for an operator.
    #
    # "web" is absent by construction: it is produced by URL submission, never by an
    # upload.
    allowed_source_types: list[str] = Field(default_factory=lambda: ["pdf", "text"])

    fetch_method: Literal["crawl4ai", "jina", "manual"] = "manual"
    jina_api_key: str | None = None
    fetch_timeout_seconds: int = 15
    max_fetch_size_mb: int = 10
    max_fetch_redirects: int = 5

    chunk_size: int = 512
    chunk_overlap: int = 64
    min_chunk_size: int = 50
    tokenizer: str = "cl100k_base"
    
    @property
    def max_file_size_bytes(self) -> int:
        """The limit as the handler needs it. Configured in megabytes because that is
        the unit an operator thinks in; compared in bytes because that is the unit a
        request arrives in."""
        return self.max_file_size_mb * 1024 * 1024


class InferenceSettings(BaseModel):
    """The knobs of the read path: what gets retrieved, and how it gets answered.

    Mirrors `rag.schemas.RetrievalConfig` and `rag.schemas.GenerationConfig` field for
    field, the way `IngestionSettings` mirrors `ChunkConfig`. The duplication is the
    price of enforced constraint 2 — `rag/` reads no environment of its own — and the
    mapping lives at the entry point (`api/app.py`), which is also what lets `eval/`
    drive the engine with a config no `.env` ever named.

    Separate from `LLMSettings`, which says *which model* answers. These say what the
    engine does around it, and they are the fields an experiment moves.
    """

    # Retrieval (rag.schemas.RetrievalConfig)
    condense_history_max_tokens: int = 2000
    rewrite_strategy: Literal["hyde", "multi-query", "none"] = "hyde"
    multi_query_count: int = 3
    dense_enabled: bool = True
    dense_top_k: int = 10
    sparse_enabled: bool = True
    sparse_top_k: int = 10
    fusion_strategy: Literal["rrf", "none"] = "rrf"
    rrf_k: int = 60
    rerank_strategy: Literal["cohere", "bge", "none"] = "none"
    rerank_top_k: int = 5
    rerank_threshold: float = 0.0
    final_top_k: int = 10

    # Generation (rag.schemas.GenerationConfig)
    max_context_tokens: int = 6000
    history_turns: int = 6
    verify_citations: bool = True
    verification_threshold: float = 0.75
    # The tokenizer both budgets are counted in. One field, not two: a context budget
    # and a history budget measured in different units would be incomparable, and
    # nothing here is model-specific enough to justify the second knob.
    tokenizer: str = "cl100k_base"


class TracingSettings(BaseModel):
    """Arize Phoenix: what each LLM call actually sent, and how long each step took.

    Complements the two things already recorded rather than replacing either. The
    `llm_calls` ledger (§8.3) answers "what did this cost?" and deliberately holds no
    prompt or completion text; structlog answers "what happened?". Neither can show
    the prompt a bad answer was generated from, or where the 9 seconds went across
    condense → rewrite → search → generate. That is what a trace is for.

    Off by default, and that is the honest default: the exporter would otherwise
    retry against a collector that is not running on every machine that has never
    heard of Phoenix. `make up` starts one, so turning it on locally is one flag.

    `endpoint` is the Phoenix collector, not the UI — they happen to share a port in
    the self-hosted image (6006), which is why the two are easy to confuse. Leave
    `api_key` blank for a local instance; it is for a hosted Phoenix.
    """

    enabled: bool = False
    endpoint: str = "http://localhost:6006"
    # The Phoenix project. The process's role is appended by `configure_tracing`
    # ("-api", "-worker", "-eval"), so two processes tracing the same notebook do not
    # interleave into one unreadable stream.
    project_name: str = "workbooklm"
    api_key: str | None = None

    _api_key_blank = field_validator("api_key", mode="before")(_blank_to_none)


class LoggingSettings(BaseModel):
    """How every process in the system writes its logs.

    `format = "auto"` reads `environment` — pretty coloured output while a human is
    watching the terminal, JSON once the lines are going to an aggregator. It stays a
    knob rather than a plain derivation of `environment` because the one thing you
    cannot debug in production is production's own output format; forcing "json"
    locally reproduces it exactly.
    """

    level: LogLevel = "INFO"
    format: Literal["auto", "json", "console"] = "auto"

    # Libraries that are useful at WARNING and unreadable below it — boto3 narrates
    # every signature calculation at DEBUG and buries the application's own lines. A
    # dict rather than a hardcoded list so an operator can quiet a new dependency, or
    # turn one of these back up while chasing a bug, without a code change.
    library_levels: dict[str, LogLevel] = Field(
        default_factory=lambda: {
            "boto3": "WARNING",
            "botocore": "WARNING",
            "s3transfer": "WARNING",
            "urllib3": "WARNING",
        }
    )

    @field_validator("level", mode="before")
    @classmethod
    def _uppercase_level(cls, value: object) -> object:
        """`LEVEL=debug` is what an operator writes; `Literal` wants "DEBUG"."""
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("format", mode="before")
    @classmethod
    def _lowercase_format(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("library_levels", mode="before")
    @classmethod
    def _uppercase_library_levels(cls, value: object) -> object:
        if isinstance(value, dict):
            return {
                str(name): (level.strip().upper() if isinstance(level, str) else level)
                for name, level in value.items()
            }
        return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", ".env.local"),
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        env_prefix="WORKBOOKLM_",
        extra="ignore",
        frozen=True
    )

    environment: Literal["dev", "test", "prod"] = "dev"
    debug: bool = False
    api_host: str = "0.0.0.0"
    api_port: int = 8000

    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    qdrant: QdrantSettings = Field(default_factory=QdrantSettings)
    queue: QueueSettings = Field(default_factory=QueueSettings)
    embedding: EmbeddingSettings = Field(default_factory=EmbeddingSettings)
    sparse_embedding: SparseEmbeddingSettings = Field(default_factory=SparseEmbeddingSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    inference: InferenceSettings = Field(default_factory=InferenceSettings)
    chat: ChatSettings = Field(default_factory=ChatSettings)
    agent: AgentSettings = Field(default_factory=AgentSettings)
    suggestions: SuggestionSettings = Field(default_factory=SuggestionSettings)
    storage: StorageSettings = Field(default_factory=StorageSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    ingestion: IngestionSettings = Field(default_factory=IngestionSettings)
    logging: LoggingSettings = Field(default_factory=LoggingSettings)
    tracing: TracingSettings = Field(default_factory=TracingSettings)

    @model_validator(mode="after")
    def _reject_dev_auth_in_production(self) -> "Settings":
        """A verifier that accepts `dev:someone@example.com` as proof of identity is a
        development tool. The process reading the config is the only place that can
        keep it out of production, so it refuses to boot rather than trusting a
        deployment checklist."""
        if self.environment != "prod":
            return self
        if not self.auth.enabled:
            raise ValueError("auth cannot be disabled when environment is 'prod'")
        if self.auth.provider == "dev":
            raise ValueError("auth provider 'dev' cannot be used when environment is 'prod'")
        return self

    @model_validator(mode="after")
    def _firebase_needs_a_project_id(self) -> "Settings":
        """`aud` and `iss` are both checked against the project id. Without one there
        is nothing to verify a token against, and every request would 401 at runtime
        instead of failing here at startup."""
        if (
            self.auth.enabled
            and self.auth.provider == "firebase"
            and not self.auth.firebase_project_id
        ):
            raise ValueError("auth.firebase_project_id is required when provider is 'firebase'")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
