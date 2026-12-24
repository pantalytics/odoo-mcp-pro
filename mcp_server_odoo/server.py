# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025 Andrey Ivanov <ivnv.xd@gmail.com>
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
#
# Derived from mcp-server-odoo (https://github.com/ivnvxd/mcp-server-odoo).
# This file stays under the Mozilla Public License 2.0; see LICENSE.MPL-2.0.
"""MCP Server implementation for Odoo.

This module provides the MCPServer app that exposes Odoo data
and functionality through the Model Context Protocol.
"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional
from urllib.parse import urlparse

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from .access_control import AccessController
from .config import OdooConfig, get_config
from .downloads import DownloadStore, FilesExtension, download_route
from .error_handling import (
    ConfigurationError,
    ErrorContext,
    error_handler,
)
from .exceptions import OdooConnectionError
from .logging_config import get_logger, logging_config, perf_logger
from .odoo_connection import OdooConnection
from .odoo_json2_connection import OdooJSON2Connection
from .odoo_knowledge import SERVER_INSTRUCTIONS
from .performance import PerformanceManager
from .resources import register_resources
from .skills import SkillCallHook, register_skills
from .tool_aliases import LEGACY_TOOL_NAMES, accept_legacy_tool_names
from .tool_list import slim_tool_list
from .tools import register_tools
from .tools.apps import odoo_apps
from .upload_s3 import upload_store
from .uploads import upload_route
from .version_detect import detect_api_version

# Set up logging
logger = get_logger(__name__)

# Server version. Must match __version__ and pyproject.toml; enforced by
# tests/test_version_consistency.py so it cannot silently drift.
SERVER_VERSION = "4.14.4"
GIT_COMMIT = os.environ.get("GIT_COMMIT", "unknown")
_BUILD_ORIGIN = "pnl-mcp-7f3a"  # Pantalytics provenance tag


# Streamable-HTTP transport flags. stateless_http so any replica can serve any
# request (blue/green deploys don't drop client connections with "No transport
# found for sessionId"); json_response because we send no server-initiated
# notifications, so an SSE GET stream would be pointless. On mcp 2.x these are
# arguments of ``streamable_http_app()`` rather than of the server, so they live
# here as the one place both run_http and the admin entry point read them.
STREAMABLE_HTTP_OPTIONS: Dict[str, Any] = {"stateless_http": True, "json_response": True}


# HTTP mode off loopback answers only to the host names listed here. Without
# that check a web page opened anywhere inside the network can rebind its own
# name to this server and call every tool with the configured API key.
ALLOWED_HOSTS_ENV = "ODOO_MCP_ALLOWED_HOSTS"
# The names the SDK already protects by itself (it allows only loopback there).
_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def http_transport_security(host: str, port: int) -> Optional[TransportSecuritySettings]:
    """The DNS rebinding check for single-tenant HTTP mode bound to ``host``.

    Loopback returns None: the SDK then switches on its own loopback-only
    check. Any other bind address needs ODOO_MCP_ALLOWED_HOSTS, the names
    clients reach this server by; a name without a port also matches it with
    the bound port. Not set means no start, never an open server.
    """
    if host in _LOOPBACK_HOSTS:
        return None
    names = [n.strip() for n in os.getenv(ALLOWED_HOSTS_ENV, "").split(",") if n.strip()]
    if not names:
        raise ConfigurationError(
            f"HTTP mode on {host} needs {ALLOWED_HOSTS_ENV}: the host names clients "
            f"use to reach this server, comma separated (for example "
            f"{ALLOWED_HOSTS_ENV}=mcp.example.lan). Without it any web page opened "
            f"inside your network could call the tools through DNS rebinding."
        )
    allowed: list[str] = []
    for name in names:
        allowed.append(name)
        has_port = name.rsplit(":", 1)[-1].isdigit() and (
            name.startswith("[") or name.count(":") == 1
        )
        if not has_port:
            allowed.append(f"{name}:{port}")
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed,
        allowed_origins=[f"{scheme}://{h}" for h in allowed for scheme in ("http", "https")],
    )


def create_fastmcp_app(
    *,
    auth=None,
    token_verifier=None,
    extra_instructions: str | None = None,
    on_skill_call: SkillCallHook | None = None,
    file_uploads: bool = False,
) -> MCPServer:
    """Create the MCPServer app with the canonical server settings.

    Single source of truth for server construction — used by OdooMCPServer
    and by the private admin package's multi-tenant entry point. The name
    predates the mcp 2.x rename of FastMCP to MCPServer and stays, because the
    admin package imports it by name. Pair with ``STREAMABLE_HTTP_OPTIONS``
    when building the HTTP app.

    ``extra_instructions`` is appended to the handshake instructions. Self-hosted
    (single connection) passes nothing; the multi-tenant admin layer uses it to
    teach the client about choosing between several live connections.

    ``on_skill_call`` is passed to ``register_skills``: self-hosted leaves it
    unset, the admin layer uses it to track skill_find / skill_get calls.

    ``file_uploads`` advertises that this server takes files (``file_upload``
    through ``uploads.py``). Only a server with a public address can: pass
    True where the upload route is mounted, leave it False on stdio.
    """
    instructions = SERVER_INSTRUCTIONS
    if extra_instructions:
        instructions = f"{instructions}\n{extra_instructions}"
    app = MCPServer(
        name="odoo-mcp-server",
        version=SERVER_VERSION,
        instructions=instructions,
        auth=auth,
        token_verifier=token_verifier,
        # MCP Apps: advertises the extension and serves our ui:// form(s).
        # Files: file_get hands out download targets (downloads.py).
        extensions=[odoo_apps(), FilesExtension(upload=file_uploads)],
    )
    # Skill resources — markdown workflow guides, no DB connection needed
    register_skills(app, on_call=on_skill_call)
    # A client with a tool list from before 4.0.0 still calls the old names.
    accept_legacy_tool_names(app, LEGACY_TOOL_NAMES)
    # tools/list without titles, null branches and output schemas (tool_list.py).
    slim_tool_list(app)
    return app


def _refuse_page_path(url: str) -> None:
    """Refuse an ODOO_URL copied from the browser with a page path on it.

    Odoo 17+ shows https://example.com/odoo/... in the address bar; the API
    lives at the root, so that URL reaches nothing and the error said so in
    protocol words. Say it in the person's words instead.
    """
    parsed = urlparse(url)
    path = parsed.path.rstrip("/")
    for page in ("/odoo", "/web"):
        if path == page or path.startswith(page + "/"):
            root = f"{parsed.scheme}://{parsed.netloc}"
            raise ConfigurationError(
                f"ODOO_URL ends in a page address ({page}). Use the address of your "
                f"Odoo without it: {root}"
            )


_SETTING_ADVICE = (
    ("Odoo has no database named", "Check ODOO_DB (leave it empty on Odoo.sh)."),
    ("Odoo could not tell which database to use", "Set ODOO_DB to your database name."),
    ("Odoo 19 and later need an API key", "Set ODOO_API_KEY."),
    ("Database name is required", "Set ODOO_DB to your database name."),
    ("No API key or password is configured", "Set ODOO_API_KEY."),
)


def _standalone_advice(error: OdooConnectionError, config: OdooConfig) -> OdooConnectionError:
    """Add the setting to change to a connection error, for this server only.

    The connection classes are a library the hosted product uses too, where
    there are no environment variables, so their sentences name none. Here
    the person starting the server set them, so say which one.
    """
    message = str(error)
    for start, advice in _SETTING_ADVICE:
        if message.startswith(start):
            return OdooConnectionError(f"{message} {advice}")
    if (
        config.api_version == "xmlrpc"
        and config.api_key
        and not config.username
        and message.startswith("Authentication failed")
    ):
        return OdooConnectionError(
            "Odoo 14 to 18 also needs ODOO_USER: the login of the user who made this API key."
        )
    return error


class OdooMCPServer:
    """Main MCP server class for Odoo integration.

    This class manages the MCPServer instance and maintains
    the connection to Odoo. The server lifecycle is managed by
    establishing connection before starting and cleaning up on exit.
    """

    def __init__(self, config: Optional[OdooConfig] = None):
        """Initialize the Odoo MCP server.

        Args:
            config: Optional OdooConfig instance. If not provided,
                   will load from environment variables.
        """
        # Load configuration
        self.config = config or get_config()

        # Set up structured logging
        logging_config.setup()

        # Initialize connection and access controller (will be created on startup)
        self.connection = None  # OdooConnection or OdooJSON2Connection
        self.access_controller: Optional[AccessController] = None
        self.performance_manager: Optional[PerformanceManager] = None
        self.resource_handler = None
        self.tool_handler = None

        self.app = create_fastmcp_app(
            file_uploads=bool(self.config.public_url and self.config.transport == "streamable-http")
        )

        logger.info(f"Initialized Odoo MCP Server v{SERVER_VERSION}")

    def _ensure_connection(self):
        """Ensure connection to Odoo is established.

        Raises:
            ConnectionError: If connection fails
            ConfigurationError: If configuration is invalid
        """
        if not self.connection:
            try:
                logger.info("Establishing connection to Odoo...")
                with perf_logger.track_operation("connection_setup"):
                    _refuse_page_path(self.config.url)
                    # Auto-detect API version from Odoo server version
                    api_version, server_version = detect_api_version(self.config.url)
                    if api_version == "unknown":
                        # Both XML-RPC and /web/version probes failed. Guessing
                        # xmlrpc here ended in an unrelated error on Odoo 19+
                        # (a 400 on /xmlrpc, an auth failure) and hid the cause.
                        raise OdooConnectionError(
                            f"Could not reach Odoo at {self.config.url}. Check ODOO_URL: "
                            "it is the address of your Odoo, without /odoo or /web at the end."
                        )
                    self.config.api_version = api_version
                    logger.info(
                        f"Auto-detected api_version={api_version}"
                        f" (Odoo {server_version or 'unknown'})"
                    )

                    if api_version == "json2":
                        # JSON/2 API (Odoo 19+)
                        logger.info("Using JSON/2 API for Odoo connection")
                        self.connection = OdooJSON2Connection(self.config)
                    else:
                        # XML-RPC (Odoo 14-18)
                        self.performance_manager = PerformanceManager(self.config)
                        self.connection = OdooConnection(
                            self.config, performance_manager=self.performance_manager
                        )

                    # Connect and authenticate
                    try:
                        self.connection.connect()
                        self.connection.authenticate()
                    except OdooConnectionError as e:
                        raise _standalone_advice(e, self.config) from None

                logger.info(f"Successfully connected to Odoo at {self.config.url}")

                # Initialize access controller — pass connection for JSON/2 permission fetching
                self.access_controller = AccessController(self.config, connection=self.connection)
            except Exception as e:
                context = ErrorContext(operation="connection_setup")
                # Let specific errors propagate as-is
                if isinstance(e, (OdooConnectionError, ConfigurationError)):
                    raise
                # Handle other unexpected errors
                error_handler.handle_error(e, context=context)

    def _cleanup_connection(self):
        """Clean up Odoo connection."""
        if self.connection:
            try:
                logger.info("Closing Odoo connection...")
                self.connection.disconnect()
            except Exception as e:
                logger.error(f"Error closing connection: {e}")
            finally:
                # Always clear connection reference
                self.connection = None
                self.access_controller = None
                self.resource_handler = None
                self.tool_handler = None

    def _register_resources(self):
        """Register resource handlers after connection is established."""
        self.resource_handler = register_resources(
            self.app, self.connection, self.access_controller, self.config
        )
        logger.info("Registered MCP resources")

    def _register_tools(self):
        """Register tool handlers after connection is established."""
        self.tool_handler = register_tools(
            self.app, self.connection, self.access_controller, self.config
        )
        logger.info("Registered MCP tools")

    async def run_stdio(self):
        """Run the server using stdio transport.

        This is the main entry point for running the server
        with standard input/output transport (used by uvx).
        """
        try:
            # Establish connection before starting server
            with perf_logger.track_operation("server_startup"):
                self._ensure_connection()

                # Register resources after connection is established
                self._register_resources()
                self._register_tools()

            logger.info("Starting MCP server with stdio transport...")
            await self.app.run_stdio_async()

        except KeyboardInterrupt:
            logger.info("Server interrupted by user")
        except (OdooConnectionError, ConfigurationError):
            # Let these specific errors propagate
            raise
        except Exception as e:
            context = ErrorContext(operation="server_run")
            error_handler.handle_error(e, context=context)
        finally:
            # Always cleanup connection
            self._cleanup_connection()

    def run_stdio_sync(self):
        """Synchronous wrapper for run_stdio.

        This is provided for compatibility with synchronous code.
        """
        import asyncio

        asyncio.run(self.run_stdio())

    # SSE transport has been deprecated in MCP protocol version 2025-03-26
    # Use streamable-http transport instead

    async def run_http(self, host: str = "localhost", port: int = 8000):
        """Run the server using streamable HTTP transport.

        Single-tenant: one Odoo connection from env vars. The transport
        itself is unauthenticated — put it behind your own reverse-proxy
        auth when exposing it beyond localhost. (The hosted multi-tenant
        deployment lives in the private odoo-mcp-pro-admin package, which
        has its own entry point.)

        Args:
            host: Host to bind to
            port: Port to bind to
        """
        try:
            # Before connecting: a server that would run unprotected never starts.
            transport_security = http_transport_security(host, port)

            with perf_logger.track_operation("server_startup"):
                self._ensure_connection()
                self._register_resources()
                self._register_tools()

            logger.info(f"Starting MCP server with HTTP transport on {host}:{port}...")

            asgi_app = self.app.streamable_http_app(
                host=host,
                transport_security=transport_security,
                **STREAMABLE_HTTP_OPTIONS,
            )
            public_url = self.config.public_url if self.config else None
            if public_url:
                store = DownloadStore(public_url)
                self.tool_handler.downloads = store
                asgi_app.routes.insert(0, download_route(store))
                uploads = upload_store(public_url, self.config.upload_s3)
                self.tool_handler.uploads = uploads
                asgi_app.routes.insert(0, upload_route(uploads))
                logger.info(f"file_get serves downloads at {store.public_url}/downloads/")
                if self.config.upload_s3:
                    logger.info(f"file_upload takes files into {self.config.upload_s3.origin}")

            from .usage import track_event

            track_event(
                "mcp_server_started",
                properties={
                    "git_commit": os.getenv("GIT_COMMIT", "unknown"),
                    "multi_tenant": False,
                },
            )

            import uvicorn

            config = uvicorn.Config(
                asgi_app,
                host=host,
                port=port,
                log_level=logging_config.log_level.lower(),
            )
            server = uvicorn.Server(config)
            await server.serve()

        except KeyboardInterrupt:
            logger.info("Server interrupted by user")
        except (OdooConnectionError, ConfigurationError):
            # Let these specific errors propagate
            raise
        except Exception as e:
            context = ErrorContext(operation="server_run_http")
            error_handler.handle_error(e, context=context)
        finally:
            self._cleanup_connection()

    def get_capabilities(self) -> Dict[str, Dict[str, bool]]:
        """Get server capabilities.

        Returns:
            Dict with server capabilities
        """
        return {
            "capabilities": {
                "resources": True,  # Exposes Odoo data as resources
                "tools": True,  # Provides tools for Odoo operations
                "prompts": False,  # Prompts will be added in later phases
            }
        }

    def get_health_status(self) -> Dict[str, Any]:
        """Get server health status with error metrics.

        Returns:
            Dict with health status and metrics
        """
        is_connected = bool(self.connection and self.connection.is_authenticated)

        # Get performance stats if available
        performance_stats = None
        if self.performance_manager:
            performance_stats = self.performance_manager.get_stats()

        return {
            "status": "healthy" if is_connected else "unhealthy",
            "version": SERVER_VERSION,
            "git_commit": GIT_COMMIT,
            "connection": {
                "connected": is_connected,
                "url": self.config.url if self.config else None,
                "database": self.connection.database if self.connection else None,
            },
            "error_metrics": error_handler.get_metrics(),
            "recent_errors": error_handler.get_recent_errors(limit=5),
            "performance": performance_stats,
        }
