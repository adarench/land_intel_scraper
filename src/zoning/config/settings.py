from functools import lru_cache
from pathlib import Path
from typing import Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="ZONING_", extra="ignore")

    env: str = "dev"
    database_url: str = "sqlite:///./zoning.db"
    storage_backend: str = "local"
    local_storage_root: Path = Path("./data")
    azure_blob_connection_string: Optional[str] = None
    azure_blob_account_url: Optional[str] = None
    azure_blob_credential: Optional[str] = None
    http_user_agent: str = Field(default="UtahZoningIntelBot/0.1")
    http_timeout_seconds: int = 30
    rate_limit_per_domain_seconds: float = 1.0
    llm_api_base_url: str = "https://api.openai.com/v1"
    llm_api_key: Optional[str] = None
    llm_model: str = "gpt-4.1-mini"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
