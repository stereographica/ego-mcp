"""Configuration for the derived (batch) layer.

The derived batch runs in a separate process and never embeds anything, so it
must not require an API key. ``EgoConfig.from_env()`` raises when the provider
key is missing, hence this narrower configuration object which reads only the
two environment variables the batch actually needs.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ego_mcp._env import env_data_dir
from ego_mcp.timezone_utils import checked_timezone_name


@dataclass(frozen=True)
class DerivedConfig:
    """Immutable configuration for ``python -m ego_mcp.derived``.

    Environment variables:
        EGO_MCP_DATA_DIR: Data directory (default: ~/.ego-mcp/data)
        EGO_MCP_TIMEZONE: IANA timezone ID (default: "UTC")
    """

    data_dir: Path
    timezone: str

    @classmethod
    def from_env(cls) -> DerivedConfig:
        """Construct DerivedConfig from environment variables."""
        return cls(data_dir=env_data_dir(), timezone=checked_timezone_name())
