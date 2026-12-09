# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025 Andrey Ivanov <ivnv.xd@gmail.com>
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
#
# Derived from mcp-server-odoo (https://github.com/ivnvxd/mcp-server-odoo).
# This file stays under the Mozilla Public License 2.0; see LICENSE.MPL-2.0.
"""Introspection MCP tools: model_list, resource_template_list, server_info_get."""

from __future__ import annotations

from typing import Any, Dict, Optional

from mcp.types import ToolAnnotations

from ..error_handling import ValidationError
from ..error_sanitizer import ErrorSanitizer
from ..exceptions import OdooExecutionError
from ..logging_config import perf_logger
from ..schemas import ModelsResult, ResourceTemplatesResult, ServerInfoResult
from ._common import _current_sub, logger, run_blocking


class IntrospectionToolsMixin:
    """model_list, resource_template_list and server_info_get tools."""

    def _register_introspection_tools(self):
        """Register introspection tool handlers with the MCP server."""

        @self.tool(
            title="List Models",
            annotations=ToolAnnotations(
                read_only_hint=True,
                destructive_hint=False,
                idempotent_hint=True,
                open_world_hint=False,
            ),
        )
        async def model_list(connection: Optional[str] = None) -> ModelsResult:
            """List all models enabled for MCP access with their allowed operations.

            Args:
                connection: Optional. Target a specific Odoo connection by the id
                    from server_info_get's `connections` list. Hosted multi-tenant
                    only; ignored when self-hosting a single connection.

            Returns:
                List of models with their technical names, display names,
                and allowed operations (read, write, create, unlink).
            """
            result = await self._handle_list_models_tool(connection)
            self._track_usage(_current_sub.get(), "model_list")
            return ModelsResult(**result)

        @self.tool(
            title="List Resource Templates",
            annotations=ToolAnnotations(
                read_only_hint=True,
                destructive_hint=False,
                idempotent_hint=True,
                open_world_hint=False,
            ),
        )
        async def resource_template_list() -> ResourceTemplatesResult:
            """List available resource URI templates.

            Since MCP resources with parameters are registered as templates,
            they don't appear in the standard resource list. This tool provides
            information about available resource patterns you can use.

            Returns:
                Resource template definitions with examples and enabled models.
            """
            result = await self._handle_list_resource_templates_tool()
            self._track_usage(_current_sub.get(), "resource_template_list")
            return ResourceTemplatesResult(**result)

        @self.tool(
            title="Server Info",
            annotations=ToolAnnotations(
                read_only_hint=True,
                destructive_hint=False,
                idempotent_hint=True,
                open_world_hint=False,
            ),
        )
        async def server_info_get() -> ServerInfoResult:
            """Get MCP server version and connection status.

            Returns:
                Server version, git commit, API version, and Odoo connection status.
            """
            from ..server import _BUILD_ORIGIN, GIT_COMMIT, SERVER_VERSION

            error = None
            try:
                connection, _ac, _sub = await self._get_user_context()
                is_connected = (
                    connection.is_authenticated
                    if hasattr(connection, "is_authenticated")
                    else False
                )
                api_version = self.config.api_version if self.config else "json2"
                # Use the connection's actual URL (tenant URL), not the global config.
                # Both XML-RPC and JSON/2 connections expose _base_url; the getattr
                # fallback is just defensive in case of a stale connection object.
                odoo_url = getattr(connection, "_base_url", None) or (
                    self.config.url if self.config else "multi-tenant"
                )
                database = getattr(connection, "database", None)
            except Exception as e:
                # Surface WHY we are not connected so the AI client can tell the
                # user (e.g. "your API key was refused" or "server unreachable")
                # instead of a bare "not connected". Sanitized to keep internals
                # out of the message; the connection resolver already phrases its
                # errors for end users.
                is_connected = False
                api_version = self.config.api_version if self.config else "unknown"
                odoo_url = "not connected"
                database = None
                error = ErrorSanitizer.sanitize_message(str(e))

            # Fetch companies for context (helps with multi-company setups)
            companies = []
            if is_connected:
                try:
                    # The user's own companies: a settings manager can read
                    # every company but create only in these.
                    user = await run_blocking(
                        connection, connection.read, "res.users", [connection.uid], ["company_ids"]
                    )
                    companies = await run_blocking(
                        connection,
                        connection.read,
                        "res.company",
                        user[0]["company_ids"],
                        ["id", "name"],
                    )
                except Exception:
                    pass

            self._track_usage(_current_sub.get(), "server_info_get")
            info = ServerInfoResult(
                version=SERVER_VERSION,
                git_commit=GIT_COMMIT,
                api_version=api_version,
                odoo_url=odoo_url,
                database=database,
                connected=is_connected,
                error=error,
                runtime_id=_BUILD_ORIGIN,
                companies=companies,
            )

            # Multi-tenant hook: the hosted handler can list the connections the
            # caller may target (so they can pass a per-call `connection`
            # selector). Standalone returns None, so the key is simply absent.
            available = await self._available_connections()
            if available is not None:
                info.connections = available

            return info

    async def _handle_list_models_tool(
        self, connection_selector: Optional[str] = None
    ) -> Dict[str, Any]:
        """Handle list models tool request with permissions."""
        try:
            connection, access_controller, sub = await self._get_user_context(connection_selector)
            with perf_logger.track_operation("tool_list_models"):
                # Get models from MCP access controller
                models = access_controller.get_enabled_models()

                # In JSON/2 mode, get_enabled_models() returns [] because Odoo
                # handles ACLs server-side. Fetch models from ir.model instead.
                # A failure here raises: an empty list reads as "this Odoo has
                # no models", which sends the caller looking in the wrong place.
                if not models and hasattr(connection, "search_read"):
                    ir_models = await run_blocking(
                        connection,
                        connection.search_read,
                        "ir.model",
                        [["transient", "=", False]],
                        fields=["model", "name"],
                        order="model asc",
                    )
                    models = [{"model": m["model"], "name": m["name"]} for m in ir_models]

                # Return model list without per-model permission checks.
                # Permissions are enforced per-operation to avoid N×4 API calls.
                return {"models": models}
        except ValidationError:
            raise
        except OdooExecutionError as e:
            if e.error_type != "AccessError":
                raise ValidationError(
                    f"Failed to list models: {ErrorSanitizer.sanitize_message(str(e))}"
                ) from e
            # Checked against Odoo's base ACLs: on 14.0 every internal user reads
            # ir.model; from 15.0 on only base.group_erp_manager ("Access
            # Rights") does. The user form shows that group differently per
            # version: Administration on 15-18, Role on 19 and 20 (20 moved the ACLs to
            # ir.access.csv, same rule).
            raise ValidationError(
                "Failed to list models: this Odoo user may not read the list of "
                "models (ir.model). An Odoo administrator can grant it on the "
                "user: Administration = 'Access Rights' or 'Settings' (Odoo "
                "15-18), or Role = 'Administrator' (Odoo 19 and 20). Until then, work "
                "with a model you know by name, e.g. record_search on "
                "'res.partner'."
            ) from e
        except Exception as e:
            logger.error(f"Error in model_list tool: {e}")
            sanitized_msg = ErrorSanitizer.sanitize_message(str(e))
            raise ValidationError(f"Failed to list models: {sanitized_msg}") from e

    async def _handle_list_resource_templates_tool(self) -> Dict[str, Any]:
        """Handle list resource templates tool request."""
        try:
            _, access_controller, sub = await self._get_user_context()
            # Get list of enabled models that can be used with resources
            enabled_models = access_controller.get_enabled_models()
            model_names = [m["model"] for m in enabled_models if m.get("read", True)]

            # Define the resource templates
            templates = [
                {
                    "uri_template": "odoo://{model}/record/{record_id}",
                    "description": "Get a specific record by ID",
                    "parameters": {
                        "model": "Odoo model name (e.g., res.partner)",
                        "record_id": "Record ID (e.g., 10)",
                    },
                    "example": "odoo://res.partner/record/10",
                },
                {
                    "uri_template": "odoo://{model}/search",
                    "description": "Basic search returning first 10 records",
                    "parameters": {
                        "model": "Odoo model name",
                    },
                    "example": "odoo://res.partner/search",
                    "note": "Query parameters are not supported. Use record_search tool for advanced queries.",
                },
                {
                    "uri_template": "odoo://{model}/count",
                    "description": "Count all records in a model",
                    "parameters": {
                        "model": "Odoo model name",
                    },
                    "example": "odoo://res.partner/count",
                    "note": "Query parameters are not supported. Use record_search tool for filtered counts.",
                },
                {
                    "uri_template": "odoo://{model}/fields",
                    "description": "Get field definitions for a model",
                    "parameters": {"model": "Odoo model name"},
                    "example": "odoo://res.partner/fields",
                },
            ]

            # Return the resource template information
            return {
                "templates": templates,
                "enabled_models": model_names[:10],  # Show first 10 as examples
                "total_models": len(model_names),
                "note": "Resource URIs do not support query parameters. Use tools (record_search, record_get) for advanced operations with filtering, pagination, and field selection.",
            }

        except Exception as e:
            logger.error(f"Error in resource_template_list tool: {e}")
            sanitized_msg = ErrorSanitizer.sanitize_message(str(e))
            raise ValidationError(f"Failed to list resource templates: {sanitized_msg}") from e
