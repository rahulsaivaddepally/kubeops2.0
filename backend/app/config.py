"""Centralized application configuration loaded from environment variables.

Every setting can be overridden using environment variables or a `.env` file.
Never hardcode AWS credentials, LLM API keys, or database passwords here.
"""

from functools import lru_cache
from typing import List

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _split_csv(value: str) -> List[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application metadata
    app_name: str = "Intelligent Kubernetes Operations Platform"
    app_env: str = "development"
    log_level: str = "INFO"
    cors_origins: str = "http://localhost:5173,http://localhost:3000,http://localhost:8080"

    # Operator authentication token (required in production; protects all non-health endpoints)
    api_auth_token: str = ""

    # Database (PostgreSQL recommended; SQLite supported for local tests)
    database_url: str = Field(
        default="postgresql+psycopg://k8sops:change-me-in-production@localhost:5432/k8sops",
        description="SQLAlchemy database connection string.",
    )

    # Kubernetes client configuration
    # mock | kubeconfig | incluster | auto
    k8s_mode: str = "mock"
    kubeconfig_path: str = ""
    remediation_kubeconfig_path: str = ""
    remediation_token_path: str = ""

    # Security / RBAC policy boundaries
    readonly_namespaces: str = "dev-team,test-team,default"
    allowed_namespaces: str = "dev-team"
    remediation_enabled: bool = True
    max_cpu_limit_millicores: int = 2000
    max_memory_limit_mi: int = 2048

    # AI / LLM provider: mock | bedrock | openai_compatible
    ai_provider: str = "mock"
    aws_region: str = "us-east-1"
    bedrock_model_id: str = "global.anthropic.claude-sonnet-4-6"
    llm_api_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    llm_timeout_seconds: int = 25

    # Optional Prometheus integration
    prometheus_url: str = ""
    prometheus_timeout_seconds: int = 5

    # Remediation / verification tuning
    verification_timeout_seconds: int = 180

    # Continuous background pod monitoring (never crashes the app on cluster errors)
    auto_monitor_enabled: bool = True
    auto_monitor_interval_seconds: int = 30
    alert_webhook_url: str = ""

    @property
    def cors_origin_list(self) -> List[str]:
        return _split_csv(self.cors_origins)

    @property
    def readonly_namespace_list(self) -> List[str]:
        return _split_csv(self.readonly_namespaces)

    @property
    def allowed_namespace_list(self) -> List[str]:
        return _split_csv(self.allowed_namespaces)


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
