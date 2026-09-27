# /src/config.py

from functools import lru_cache
from typing import Annotated, Literal
from urllib.parse import quote_plus

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict


def _stripped(transform) -> BeforeValidator:
    return BeforeValidator(lambda v: transform(v.strip()) if isinstance(v, str) else v)


# An empty key in .env means "absent", not an empty string.
OptStr = Annotated[str | None, BeforeValidator(lambda value: value or None)]
LogLevel = Annotated[
    Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"], _stripped(str.upper)
]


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
    api_key: OptStr = None
    collection_prefix: str = "notebook_"

    @property
    def url(self) -> str:
        return f"{'https' if self.use_tls else 'http'}://{self.host}:{self.port}"


class StorageSettings(BaseModel):
    """Object storage speaking the S3 protocol: MinIO in dev, real S3 in prod."""

    endpoint: OptStr = None
    access_key: OptStr = "minioadmin"
    secret_key: OptStr = "minioadmin"
    bucket: str = "workbooklm-uploads"
    region: str = "us-east-1"
    presign_expires: int = 3600


EmbeddingProvider = Literal["ollama", "openai", "cloudflare"]

DEFAULT_EMBEDDING_MODELS: dict[str, str] = {
    "ollama": "qwen3-embedding:0.6b",
    "openai": "text-embedding-3-small",
    "cloudflare": "@cf/baai/bge-m3",
}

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
    api_key: OptStr = None
    base_url: OptStr = None


class CloudflareEmbeddingSettings(BaseModel):
    """Workers AI. The token needs the "Workers AI: Read" permission on the account."""

    account_id: OptStr = None
    api_token: OptStr = None
    base_url: str = "https://api.cloudflare.com/client/v4"


class EmbeddingSettings(BaseModel):
    """The dense embedder: which provider is live, and every provider's credentials."""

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
        """Resolve a blank `model` / `dimensions` from the provider tables."""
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
        """Fail at boot, not on the first ingest, when the live provider cannot work."""
        if self.provider == "cloudflare" and not (
            self.cloudflare.account_id and self.cloudflare.api_token
        ):
            raise ValueError(
                "embedding.provider=cloudflare needs WORKBOOKLM_EMBEDDING__CLOUDFLARE__ACCOUNT_ID "
                "and WORKBOOKLM_EMBEDDING__CLOUDFLARE__API_TOKEN"
            )
        return self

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
    """BM25 sparse vectors, the second leg of hybrid retrieval (§4.2)."""

    enabled: bool = True
    model: str = "Qdrant/bm25"
    language: str = "english"
    disable_stemmer: bool = False
    cache_dir: OptStr = None


class LLMSettings(BaseModel):
    provider: Literal["openai", "ollama", "gemini"] = "openai"
    base_url: str | None = "https://api.openai.com/v1"
    model: str = "gpt-4o"
    api_key: OptStr = None
    temperature: float = 0.0
    max_tokens: int = 4096


class ChatSettings(BaseModel):
    """The chat gateway's own knobs."""

    thread_ttl_seconds: int = Field(default=3600, ge=60)
    shutdown_grace_seconds: float = Field(default=5.0, ge=0)
    stop_grace_seconds: float = Field(default=5.0, ge=0)
    engine: Literal["rag", "agent"] = "rag"


class AgentSettings(BaseModel):
    """Knobs for the agent answer engine."""

    max_searches: int = Field(default=3, ge=1)
    recursion_limit: int = Field(default=25, ge=5)
    context_token_budget: int = Field(default=6000, ge=1000)
    subagents_enabled: bool = Field(default=False)


class SuggestionSettings(BaseModel):
    """Suggested questions: chips after an answer, and a notebook's opening questions."""

    followup_count: int = Field(default=3, ge=0, le=6)
    starter_count: int = Field(default=5, ge=0, le=10)
    starter_chunks_per_source: int = Field(default=3, ge=1, le=10)
    starter_max_sources: int = Field(default=12, ge=1, le=50)
    starter_debounce_seconds: float = Field(default=15.0, ge=0)


class AuthSettings(BaseModel):
    """Identity is delegated to Firebase; permission is decided here."""

    enabled: bool = True
    provider: Literal["firebase", "dev"] = "firebase"
    firebase_project_id: OptStr = None
    firebase_credentials_path: OptStr = None
    bootstrap_admin_emails: list[str] = Field(default_factory=list)
    last_seen_throttle_seconds: int = 300
    admin_audit_enabled: bool = True

    @field_validator("bootstrap_admin_emails", mode="before")
    @classmethod
    def _split_and_normalize(cls, value: object) -> object:
        """Accept "a@x.com, b@y.com" as well as a JSON list — a .env holds strings."""
        if isinstance(value, str):
            value = value.split(",")
        if isinstance(value, list):
            return [str(item).strip().lower() for item in value if str(item).strip()]
        return value


class IngestionSettings(BaseModel):
    """Settings for the ingestion of source documents into the system."""

    max_file_size_mb: int = 50
    max_sources_per_notebook: int = 50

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
        """The limit as the handler needs it."""
        return self.max_file_size_mb * 1024 * 1024


class InferenceSettings(BaseModel):
    """The knobs of the read path: what gets retrieved, and how it gets answered."""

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

    max_context_tokens: int = 6000
    history_turns: int = 6
    verify_citations: bool = True
    verification_threshold: float = 0.75
    tokenizer: str = "cl100k_base"


class TracingSettings(BaseModel):
    """Arize Phoenix: what each LLM call actually sent, and how long each step took."""

    enabled: bool = False
    endpoint: str = "http://localhost:6006"
    project_name: str = "workbooklm"
    api_key: OptStr = None


class LoggingSettings(BaseModel):
    """How every process in the system writes its logs."""

    level: LogLevel = "INFO"
    format: Annotated[Literal["auto", "json", "console"], _stripped(str.lower)] = "auto"

    library_levels: dict[str, LogLevel] = Field(
        default_factory=lambda: {
            "boto3": "WARNING",
            "botocore": "WARNING",
            "s3transfer": "WARNING",
            "urllib3": "WARNING",
        }
    )


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", ".env.local"),
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        env_prefix="WORKBOOKLM_",
        extra="ignore",
        frozen=True,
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
        development tool.
        """
        if self.environment != "prod":
            return self
        if not self.auth.enabled:
            raise ValueError("auth cannot be disabled when environment is 'prod'")
        if self.auth.provider == "dev":
            raise ValueError("auth provider 'dev' cannot be used when environment is 'prod'")
        return self

    @model_validator(mode="after")
    def _firebase_needs_a_project_id(self) -> "Settings":
        """`aud` and `iss` are both checked against the project id."""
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
