# /src/config.py

from functools import lru_cache
from typing import Literal
from urllib.parse import quote_plus

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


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


class RedisSettings(BaseModel):
    host: str = "localhost"
    port: int = 6379
    db: int = 0
    password: str | None = None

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

    @property
    def url(self) -> str:
        return f"{'https' if self.use_tls else 'http'}://{self.host}:{self.port}"


class StorageSettings(BaseModel): ...


class EmbeddingSettings(BaseModel):
    provider: Literal["openai", "ollama", "gemini"] = "ollama"
    base_url: str | None = "http://localhost:11434"
    model: str = "qwen3-embedding"
    dimensions: int = 1536


class LLMSettings(BaseModel):
    provider: Literal["openai", "ollama", "gemini"] = "openai"
    base_url: str | None = "https://api.openai.com/v1"
    model: str = "gpt-4o"
    api_key: str | None = None
    temperature: float = 0.0
    max_tokens: int = 4096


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
    redis: RedisSettings = Field(default_factory=RedisSettings)
    embedding: EmbeddingSettings = Field(default_factory=EmbeddingSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    storage: StorageSettings = Field(default_factory=StorageSettings)


@lru_cache
def get_settings() -> Settings:
    return Settings()
