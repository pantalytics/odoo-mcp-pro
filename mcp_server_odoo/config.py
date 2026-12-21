# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025 Andrey Ivanov <ivnv.xd@gmail.com>
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
#
# Derived from mcp-server-odoo (https://github.com/ivnvxd/mcp-server-odoo).
# This file stays under the Mozilla Public License 2.0; see LICENSE.MPL-2.0.
"""Configuration management for Odoo MCP Server.

This module handles loading and validation of environment variables
for connecting to Odoo via JSON/2 or XML-RPC.
"""

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Literal, Mapping, Optional

from dotenv import load_dotenv

from .s3_sign import S3Settings

UPLOAD_S3_VARS = {
    "endpoint": "ODOO_MCP_UPLOAD_S3_ENDPOINT",
    "region": "ODOO_MCP_UPLOAD_S3_REGION",
    "bucket": "ODOO_MCP_UPLOAD_S3_BUCKET",
    "access_key": "ODOO_MCP_UPLOAD_S3_ACCESS_KEY",
    "secret_key": "ODOO_MCP_UPLOAD_S3_SECRET_KEY",
}
"""The upload bucket (ADR 0005): all five, or none and uploads stay in memory."""


def load_upload_s3_settings(env: Optional[Mapping[str, str]] = None) -> Optional[S3Settings]:
    """The upload bucket from the environment, None when none is configured.

    A partial configuration is an error, never a quiet fall back to memory:
    whoever set four of the five meant uploads to go to the bucket.
    """
    env = os.environ if env is None else env
    values = {field: (env.get(var) or "").strip() for field, var in UPLOAD_S3_VARS.items()}
    if not any(values.values()):
        return None
    missing = [UPLOAD_S3_VARS[f] for f, v in values.items() if not v]
    if missing:
        raise ValueError(
            "The upload bucket needs all of ODOO_MCP_UPLOAD_S3_*; missing: " + ", ".join(missing)
        )
    return S3Settings(**values)


@dataclass
class OdooConfig:
    """Configuration for Odoo connection and MCP server settings."""

    # Odoo URL (required)
    url: str = ""

    # Authentication (one method required)
    api_key: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None

    # Optional fields with defaults
    database: Optional[str] = None
    log_level: str = "INFO"
    default_limit: int = 100
    max_limit: int = 500
    max_smart_fields: int = 15

    # MCP transport configuration
    transport: Literal["stdio", "streamable-http"] = "stdio"
    host: str = "localhost"
    port: int = 8000
    # Address clients reach the HTTP server at, for file_get's download links.
    # Unset: file_get points to the file in Odoo instead (stdio has no links).
    public_url: Optional[str] = None
    # Upload bucket (ODOO_MCP_UPLOAD_S3_*). Unset: uploads stay in memory.
    upload_s3: Optional[S3Settings] = None

    # API version: set by auto-detection after connecting (json2 for Odoo 19+, xmlrpc for 14-18)
    api_version: Literal["auto", "xmlrpc", "json2"] = "auto"

    # Skip validation for multi-tenant mode (no Odoo config at startup)
    skip_validation: bool = False

    def __post_init__(self):
        """Validate configuration after initialization."""
        if self.skip_validation:
            return

        # Validate URL
        if not self.url:
            raise ValueError("ODOO_URL is required")

        # Ensure URL format
        if not self.url.startswith(("http://", "https://")):
            raise ValueError("ODOO_URL must start with http:// or https://")

        # Validate authentication
        has_api_key = bool(self.api_key)
        has_credentials = bool(self.username and self.password)

        if not has_api_key and not has_credentials:
            raise ValueError(
                "Authentication required: provide either ODOO_API_KEY or "
                "both ODOO_USER and ODOO_PASSWORD"
            )

        if self.public_url and not self.public_url.startswith(("http://", "https://")):
            raise ValueError("ODOO_MCP_PUBLIC_URL must start with http:// or https://")

        if self.upload_s3 and not self.public_url:
            raise ValueError(
                "ODOO_MCP_UPLOAD_S3_* needs ODOO_MCP_PUBLIC_URL: the upload page lives there"
            )

        # Validate numeric fields
        if self.default_limit <= 0:
            raise ValueError("ODOO_MCP_DEFAULT_LIMIT must be positive")

        if self.max_limit <= 0:
            raise ValueError("ODOO_MCP_MAX_LIMIT must be positive")

        if self.default_limit > self.max_limit:
            raise ValueError("ODOO_MCP_DEFAULT_LIMIT cannot exceed ODOO_MCP_MAX_LIMIT")

        # Validate log level
        valid_log_levels = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        if self.log_level.upper() not in valid_log_levels:
            raise ValueError(
                f"Invalid log level: {self.log_level}. "
                f"Must be one of: {', '.join(valid_log_levels)}"
            )

        # Validate transport
        valid_transports = {"stdio", "streamable-http"}
        if self.transport not in valid_transports:
            raise ValueError(
                f"Invalid transport: {self.transport}. "
                f"Must be one of: {', '.join(valid_transports)}"
            )

        # Validate port
        if self.port <= 0 or self.port > 65535:
            raise ValueError("Port must be between 1 and 65535")

    @property
    def uses_api_key(self) -> bool:
        """Check if configuration uses API key authentication."""
        return bool(self.api_key)

    @property
    def uses_credentials(self) -> bool:
        """Check if configuration uses username/password authentication."""
        return bool(self.username and self.password)

    def get_endpoint_paths(self) -> Dict[str, str]:
        """Get appropriate endpoint paths based on mode.

        Returns:
            Dict[str, str]: Mapping of endpoint names to paths
        """
        return {
            "db": "/xmlrpc/2/db",
            "common": "/xmlrpc/2/common",
            "object": "/xmlrpc/2/object",
        }

    @classmethod
    def from_env(cls, env_file: Optional[Path] = None) -> "OdooConfig":
        """Create configuration from environment variables.

        Args:
            env_file: Optional path to .env file

        Returns:
            OdooConfig: Validated configuration object
        """
        return load_config(env_file)


def load_config(env_file: Optional[Path] = None) -> OdooConfig:
    """Load configuration from environment variables and .env file.

    Args:
        env_file: Optional path to .env file. If not provided,
                 looks for .env in current directory.

    Returns:
        OdooConfig: Validated configuration object

    Raises:
        ValueError: If required configuration is missing or invalid
    """
    # Check if we have a .env file or environment variables
    if env_file:
        if not env_file.exists():
            raise ValueError(
                f"Configuration file not found: {env_file}\n"
                "Please create a .env file based on .env.example"
            )
        load_dotenv(env_file)
    else:
        # Try to load .env from current directory
        default_env = Path(".env")
        env_loaded = False

        if default_env.exists():
            load_dotenv(default_env)
            env_loaded = True

        # If no .env file found and no ODOO_URL in environment, raise error
        if not env_loaded and not os.getenv("ODOO_URL"):
            raise ValueError(
                "No .env file found and ODOO_URL not set in environment.\n"
                "Please create a .env file based on .env.example or set environment variables."
            )

    # Helper function to get int with default
    def get_int_env(key: str, default: int) -> int:
        value = os.getenv(key)
        if value is None:
            return default
        try:
            return int(value)
        except ValueError:
            raise ValueError(f"{key} must be a valid integer") from None

    # Create configuration
    config = OdooConfig(
        url=os.getenv("ODOO_URL", "").strip(),
        api_key=os.getenv("ODOO_API_KEY", "").strip() or None,
        username=os.getenv("ODOO_USER", "").strip() or None,
        password=os.getenv("ODOO_PASSWORD", "").strip() or None,
        database=os.getenv("ODOO_DB", "").strip() or None,
        log_level=os.getenv("ODOO_MCP_LOG_LEVEL", "INFO").strip(),
        default_limit=get_int_env("ODOO_MCP_DEFAULT_LIMIT", 100),
        max_limit=get_int_env("ODOO_MCP_MAX_LIMIT", 500),
        max_smart_fields=get_int_env("ODOO_MCP_MAX_SMART_FIELDS", 15),
        transport=os.getenv("ODOO_MCP_TRANSPORT", "stdio").strip(),
        host=os.getenv("ODOO_MCP_HOST", "localhost").strip(),
        port=get_int_env("ODOO_MCP_PORT", 8000),
        public_url=os.getenv("ODOO_MCP_PUBLIC_URL", "").strip() or None,
        upload_s3=load_upload_s3_settings(),
    )

    return config


# Singleton configuration instance
_config: Optional[OdooConfig] = None


def get_config() -> OdooConfig:
    """Get the singleton configuration instance.

    Returns:
        OdooConfig: The configuration object

    Raises:
        ValueError: If configuration is not yet loaded
    """
    global _config
    if _config is None:
        _config = load_config()
    return _config


def set_config(config: OdooConfig) -> None:
    """Set the singleton configuration instance.

    This is primarily useful for testing.

    Args:
        config: The configuration object to set
    """
    global _config
    _config = config


def reset_config() -> None:
    """Reset the singleton configuration instance.

    This is primarily useful for testing.
    """
    global _config
    _config = None
