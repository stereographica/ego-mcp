"""Configuration management for ego-mcp."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ego_mcp._env import env_data_dir, env_path, env_text
from ego_mcp.timezone_utils import checked_timezone_name

_DEFAULT_MODELS: dict[str, str] = {
    "gemini": "gemini-embedding-001",
    "openai": "text-embedding-3-small",
}

_API_KEY_ENV: dict[str, str] = {
    "gemini": "GEMINI_API_KEY",
    "openai": "OPENAI_API_KEY",
}

_API_KEY_URLS: dict[str, str] = {
    "gemini": "https://aistudio.google.com/apikey",
    "openai": "https://platform.openai.com/api-keys",
}


@dataclass(frozen=True)
class EgoConfig:
    """Immutable configuration loaded from environment variables.

    Environment variables:
        EGO_MCP_EMBEDDING_PROVIDER: "gemini" or "openai" (default: "gemini")
        EGO_MCP_EMBEDDING_MODEL: Model name (default: provider-dependent)
        GEMINI_API_KEY / OPENAI_API_KEY: API key (required)
        EGO_MCP_DATA_DIR: Data directory (default: ~/.ego-mcp/data)
        EGO_MCP_COMPANION_NAME: Companion name (default: "Master")
        EGO_MCP_WORKSPACE_DIR: OpenClaw workspace root for Markdown sync (optional)
        EGO_MCP_TIMEZONE: IANA timezone ID (default: "UTC")
        EGO_MCP_LEXICAL_SEARCH: Enable BM25 lexical search blended into recall
            ("0"/"false"/"off" disables it; anything else enables it; default: enabled)
    """

    embedding_provider: str
    embedding_model: str
    api_key: str
    data_dir: Path
    companion_name: str
    workspace_dir: Path | None
    timezone: str
    lexical_search_enabled: bool = True

    @classmethod
    def from_env(cls) -> EgoConfig:
        """Construct EgoConfig from environment variables."""
        provider = env_text("EGO_MCP_EMBEDDING_PROVIDER", "gemini").lower()

        if provider not in ("gemini", "openai"):
            raise ValueError(
                f"Invalid embedding provider: '{provider}'. "
                "Must be 'gemini' or 'openai'."
            )

        model = env_text("EGO_MCP_EMBEDDING_MODEL", _DEFAULT_MODELS[provider])

        api_key_env = _API_KEY_ENV[provider]
        api_key = env_text(api_key_env)
        if not api_key:
            url = _API_KEY_URLS[provider]
            raise ValueError(f"{api_key_env} is not set. Get your API key at: {url}")

        lexical_search_raw = env_text("EGO_MCP_LEXICAL_SEARCH").lower()
        lexical_search_enabled = lexical_search_raw not in ("0", "false", "off")

        return cls(
            embedding_provider=provider,
            embedding_model=model,
            api_key=api_key,
            data_dir=env_data_dir(),
            companion_name=env_text("EGO_MCP_COMPANION_NAME", "Master"),
            workspace_dir=env_path("EGO_MCP_WORKSPACE_DIR"),
            timezone=checked_timezone_name(),
            lexical_search_enabled=lexical_search_enabled,
        )
