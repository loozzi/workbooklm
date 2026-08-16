# /src/config.py

from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, Field, PostgresDsn, RedisDsn
from pydantic_settings import BaseSettings, SettingsConfigDict


class DatabaseSettings(BaseModel):
    dns: PostgresDsn = "postgresql://workbooklm:workbooklm@localhost:5432/workbooklm"
    pool_size: int = 10
    echo: bool = False  


class QdrantSettings(BaseModel):
    url: str = "http://localhost:6333"
    api_key: str | None = None
    collection_prefix: str = "notebook_"


class StorageSettings(BaseModel):...


class EmbeddingSettings(BaseModel):
    provider: Literal["openai", "ollama", "gemini"] = "ollama"
    base_url: str | None = "http://localhost:11434"
    model: str = "qwen3-embedding"
    demensions: int = 1536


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
        case_sensitive=True,
        frozen=True
    )

    environment: Literal["dev", "test", "prod"] = "dev"
    debug: bool = False
    api_host: str = "0.0.0.0"
    api_port: int = 8000

    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    qdrant: QdrantSettings = Field(default_factory=QdrantSettings)
    redis_dsn: RedisDsn = "redis://localhost:6379/0"
    embedding: EmbeddingSettings = Field(default_factory=EmbeddingSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    storage: StorageSettings = Field(default_factory=StorageSettings)


@lru_cache
def get_settings() -> Settings:
    return Settings()
