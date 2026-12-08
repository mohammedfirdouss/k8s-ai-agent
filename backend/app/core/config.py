"""Application configuration.

Settings are loaded from environment variables (and a local `.env` file
if present) using pydantic-settings. See `.env.example` for the full list.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration for the service, loaded from the environment."""

    # Which LLM provider diagnoses: "anthropic" (Claude, official SDK) or
    # "openrouter" (any model OpenRouter routes to).
    LLM_PROVIDER: str = "anthropic"

    # Claude (LLM_PROVIDER=anthropic).
    ANTHROPIC_API_KEY: str = ""
    ANTHROPIC_MODEL: str = "claude-haiku-5-5"
    # low | medium | high | xhigh | max — thinking depth and token spend.
    ANTHROPIC_EFFORT: str = "medium"

    # OpenRouter (LLM_PROVIDER=openrouter).
    OPENROUTER_API_KEY: str = ""
    OPENROUTER_MODEL: str = ""

    # Read-only kubectl tool calls the agent may make per investigation to
    # dig deeper than the collected evidence. 0 (default) = single-shot
    # diagnosis; tool use is not yet measured by the evals.
    AGENT_MAX_TOOL_CALLS: int = 0

    # Path to the kubeconfig file used to talk to the cluster.
    KUBECONFIG_PATH: str = ""

    # SQLite file for investigation history. Empty = data/history.db in the
    # backend folder.
    HISTORY_DB_PATH: str = ""

    # Comma-separated host names this API answers to. There is no login, so
    # by default only requests addressed to this machine are accepted; this
    # also stops websites from reaching it by pointing their own domain at
    # 127.0.0.1 (DNS rebinding).
    ALLOWED_HOSTS: str = "localhost,127.0.0.1"

    # Comma-separated list of origins allowed to call this API.
    CORS_ORIGINS: str = "http://localhost:3000"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def allowed_hosts_list(self) -> list[str]:
        """ALLOWED_HOSTS as a clean list of host names."""
        return [host.strip() for host in self.ALLOWED_HOSTS.split(",") if host.strip()]

    @property
    def cors_origins_list(self) -> list[str]:
        """CORS_ORIGINS as a clean list of origin strings."""
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]


# A single shared settings instance for the whole app.
settings = Settings()
