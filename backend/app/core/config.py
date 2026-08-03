from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "CDSS知识生产"
    api_prefix: str = "/api"
    cors_origins: str = "http://localhost:5185,http://127.0.0.1:5185"

    data_dir: Path = Path("./data")
    upload_dir: Path = Path("./data/uploads")
    parsed_dir: Path = Path("./data/parsed")
    sqlite_path: Path = Path("./data/sqlite/zoe_cdss_knowledge.db")
    chroma_path: Path = Path("./data/chroma")
    chroma_collection: str = "zoe_cdss_knowledge_chunks"

    # --- Parser ---
    parser_api_url: str | None = None
    parser_api_key: str | None = None
    parser_timeout_seconds: int = 120

    # --- Embedding ---
    embedding_api_url: str | None = None
    embedding_api_key: str | None = None
    embedding_model: str = "doubao-embedding-vision"
    embedding_dim: int = 384
    embedding_timeout_seconds: int = 60

    # --- LLM (OpenAI-compatible) ---
    llm_api_url: str | None = None
    llm_api_key: str | None = None
    llm_model: str = "doubao-seed-2.0-pro"
    llm_timeout_seconds: int = 120

    # --- Multi-model routing ---
    llm_router_enabled: bool = False
    # model aliases for different tasks. Format: task=model (comma-separated)
    # e.g. "qa=doubao-seed-2.0-pro,code=kimi-k2.7-code,light=doubao-seed-2.0-lite"
    llm_model_qa: str = ""
    llm_model_code: str = ""
    llm_model_light: str = ""  # query rewrite, rerank, simple extraction
    llm_model_extract: str = ""  # structured knowledge extraction

    # --- Chunk ---
    default_top_k: int = 5
    chunk_size: int = 900
    chunk_overlap: int = 120

    # --- Oracle (dev only) ---
    oracle_url: str | None = None
    oracle_user: str | None = None
    oracle_password: str | None = None

    # --- Crawler ---
    crawler_timeout_seconds: int = 30
    crawler_user_agent: str = "Mozilla/5.0 (compatible; ZoeKnowledgeBot/1.0)"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    def ensure_dirs(self) -> None:
        for path in [self.data_dir, self.upload_dir, self.parsed_dir, self.sqlite_path.parent, self.chroma_path]:
            path.mkdir(parents=True, exist_ok=True)

    def resolve_model(self, task: str) -> str:
        """Resolve model name for a given task type."""
        mapping = {
            "qa": self.llm_model_qa,
            "code": self.llm_model_code,
            "light": self.llm_model_light,
            "extract": self.llm_model_extract,
        }
        model = mapping.get(task, "")
        return model if model else self.llm_model


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_dirs()
    return settings
