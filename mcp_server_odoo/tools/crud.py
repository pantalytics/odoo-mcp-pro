# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025 Andrey Ivanov <ivnv.xd@gmail.com>
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
#
# Derived from mcp-server-odoo (https://github.com/ivnvxd/mcp-server-odoo).
# This file stays under the Mozilla Public License 2.0; see LICENSE.MPL-2.0.
"""Single-record create/update/delete MCP tools."""

from __future__ import annotations

from typing import Any, Dict, Optional

from mcp.types import ToolAnnotations

from ..access_control import AccessControlError
from ..companies import company_context, write_company_context
from ..error_handling import NotFoundError, ValidationError
from ..error_sanitizer import ErrorSanitizer
from ..logging_config import perf_logger
from ..odoo_connection import OdooConnectionError
from ..schemas import CreateResult, DeleteResult, UpdateResult
from ._common import (
    _current_sub,
    logger,
    odoo_error_as_validation,
    run_blocking,
    validate_access,
)
from .attachment_content import map_attachment_content
from .field_hints import refuse_ignored_values
from .write_values import lang_context, merge_properties, prepare_values
from .write_changes import changes, describe, field_types, rows_by_id


class CrudToolsMixin:
    """record_create, record_update and record_delete tools."""

    def _register_crud_tools(self):
        """Register CRUD tool handlers with the MCP server."""

        @self.tool(
            title="Create Record",
            annotations=ToolAnnotations(
                read_only_hint=False,
                destructive_hint=False,
                idempotent_hint=False,
                open_world_hint=True,
            ),
        )
        async def record_create(
            model: str,
            values: Dict[str, Any],
            lang: Optional[str] = None,
            connection: Optional[str] = None,
        ) -> CreateResult:
            """Create a new record in an Odoo model.

            Args:
                model: The Odoo model name (e.g., 'res.partner')
                values: Field values for the new record. Datetimes may be ISO 8601;
                    an offset is converted to UTC, no offset is taken as UTC.
                lang: Optional language code such as 'de_DE'. Translatable fields
                    are written in that language (sent as context lang).
                connection: Optional. Target a specific Odoo connection by the id
                    from server_info_get's `connections` list. Hosted multi-tenant
                    only; ignored when self-hosting a single connection.

            Returns:
                Created record details with ID, URL, and confirmation.
            """
            result = await self._handle_create_record_tool(model, values, connection, lang)
            self._track_usage(_current_sub.get(), "record_create")
            return CreateResult(**result)

        @self.tool(
            title="Update Record",
            annotations=ToolAnnotations(
                read_only_hint=False,
                destructive_hint=True,  # overwrites stored values
                idempotent_hint=True,
                open_world_hint=True,
            ),
        )
        async def record_update(
            model: str,
            record_id: int,
            values: Dict[str, Any],
            lang: Optional[str] = None,
            connection: Optional[str] = None,
        ) -> UpdateResult:
            """Update an existing record. To change part of an html field (an
            article body, a description), use html_field_patch instead.

            Args:
                model: The Odoo model name (e.g., 'res.partner')
                record_id: The record ID to update
                values: Field values to update. Datetimes may be ISO 8601;
                    an offset is converted to UTC, no offset is taken as UTC.
                    For a properties field give only the keys to change, as
                    {"key": value}; the other properties are kept.
                lang: Optional language code such as 'de_DE'. Translatable fields
                    are written in that language (sent as context lang).
                connection: Optional. Target a specific Odoo connection by the id
                    from server_info_get's `connections` list. Hosted multi-tenant
                    only; ignored when self-hosting a single connection.

            Returns:
                Updated record details, and `changes`: each written field whose
                value moved, old and new.
            """
            result = await self._handle_update_record_tool(
                model, record_id, values, connection, lang
            )
            self._track_usage(_current_sub.get(), "record_update")
            return UpdateResult(**result)

        @self.tool(
            title="Delete Record",
            annotations=ToolAnnotations(
                read_only_hint=False,
                destructive_hint=True,
                idempotent_hint=False,
                open_world_hint=False,
            ),
        )
        async def record_delete(
            model: str,
            record_id: int,
            connection: Optional[str] = None,
        ) -> DeleteResult:
            """Delete a record.

            Args:
                model: The Odoo model name (e.g., 'res.partner')
                record_id: The record ID to delete
                connection: Optional. Target a specific Odoo connection by the id
                    from server_info_get's `connections` list. Hosted multi-tenant
                    only; ignored when self-hosting a single connection.

            Returns:
                Deletion confirmation with the deleted record's name and ID.
            """
            result = await self._handle_delete_record_tool(model, record_id, connection)
            self._track_usage(_current_sub.get(), "record_delete")
            return DeleteResult(**result)

    async def _handle_create_record_tool(
        self,
        model: str,
        values: Dict[str, Any],
        connection_selector: Optional[str] = None,
        lang: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Handle create record tool request."""
        try:
            connection, access_controller, sub = await self._get_user_context(
                connection_selector, writes=True
            )
            with perf_logger.track_operation("tool_create_record", model=model):
                # Check model access
                await validate_access(connection, access_controller, model, "create")

                # Ensure we're connected
                if not connection.is_authenticated:
                    raise ValidationError("Not authenticated with Odoo")

                # Validate required fields
                if not values:
                    raise ValidationError("No values provided for record creation")
                (values,) = await map_attachment_content(connection, model, [values])
                await refuse_ignored_values(connection, model, [values])
                values = (await prepare_values(connection, model, [values]))[0]

                # Create the record, in the company the values name (companies.py)
                record_id = await run_blocking(
                    connection,
                    connection.create,
                    model,
                    values,
                    context=lang_context(company_context(values), lang),
                )

                # Return only essential fields to minimize context usage
                # Users can use record_get if they need more fields. company_id
                # says which company the record landed in.
                essential_fields = ["id", "name", "display_name", "company_id"]

                # Filter to fields that actually exist on this model
                try:
                    model_fields = await run_blocking(
                        connection, connection.fields_get, model, ["string", "type"]
                    )
                    essential_fields = [f for f in essential_fields if f in model_fields]
                    if "id" not in essential_fields:
                        essential_fields.insert(0, "id")
                except Exception:
                    essential_fields = ["id"]

                # Read only the essential fields
                records = await run_blocking(
                    connection, connection.read, model, [record_id], essential_fields
                )
                if not records:
                    raise ValidationError(
                        f"Failed to read created record: {model} with ID {record_id}"
                    )

                # Process dates in the minimal record
                record = await run_blocking(
                    connection, self._process_record_dates, records[0], model, connection
                )

                # Generate direct URL to the record in Odoo
                base_url = (
                    getattr(connection, "_base_url", None)
                    or (self.config.url if self.config else "")
                ).rstrip("/")
                record_url = f"{base_url}/web#id={record_id}&model={model}&view_type=form"

                return {
                    "success": True,
                    "record": record,
                    "url": record_url,
                    "message": f"Successfully created {model} record with ID {record_id}",
                }

        except ValidationError:
            raise
        except AccessControlError as e:
            raise ValidationError(f"AccessError: {e}") from e
        except OdooConnectionError as e:
            raise odoo_error_as_validation(e, writes=True) from e
        except Exception as e:
            logger.error(f"Error in record_create tool: {e}")
            sanitized_msg = ErrorSanitizer.sanitize_message(str(e))
            raise ValidationError(f"Failed to create record: {sanitized_msg}") from e

    async def _handle_update_record_tool(
        self,
        model: str,
        record_id: int,
        values: Dict[str, Any],
        connection_selector: Optional[str] = None,
        lang: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Handle update record tool request."""
        try:
            connection, access_controller, sub = await self._get_user_context(
                connection_selector, writes=True
            )
            with perf_logger.track_operation("tool_update_record", model=model):
                # Check model access
                await validate_access(connection, access_controller, model, "write")

                # Ensure we're connected
                if not connection.is_authenticated:
                    raise ValidationError("Not authenticated with Odoo")

                # Validate input
                if not values:
                    raise ValidationError("No values provided for record update")
                (values,) = await map_attachment_content(connection, model, [values])
                await refuse_ignored_values(connection, model, [values])
                values = (await prepare_values(connection, model, [values]))[0]

                # Check the record exists. Not ["id"]: Odoo answers a read of only
                # the id with the id, missing record or not.
                # The same read keeps the written fields' old values (#256).
                types = await field_types(connection, model, values)
                existing = await run_blocking(
                    connection, connection.read, model, [record_id], ["display_name", *types]
                )
                if not existing:
                    raise NotFoundError(f"Record not found: {model} with ID {record_id}")

                # A partial properties value keeps the other properties (#255)
                merged = await merge_properties(connection, model, [record_id], values)
                values = {**values, **(merged or {}).get(record_id, {})}

                # Update the record, in its own company for company-specific values
                context = await write_company_context(connection, model, [record_id], values)
                context = lang_context(context, lang)
                success = await run_blocking(
                    connection, connection.write, model, [record_id], values, context=context
                )

                # Return only essential fields to minimize context usage
                # Users can use record_get if they need more fields
                essential_fields = ["id", "name", "display_name"]

                # Filter to fields that actually exist on this model
                try:
                    model_fields = await run_blocking(
                        connection, connection.fields_get, model, ["string", "type"]
                    )
                    essential_fields = [f for f in essential_fields if f in model_fields]
                    if "id" not in essential_fields:
                        essential_fields.insert(0, "id")
                except Exception:
                    essential_fields = ["id"]

                # Read only the essential fields
                read_back = list(dict.fromkeys([*essential_fields, *types]))
                records = await run_blocking(
                    connection, connection.read, model, [record_id], read_back
                )
                if not records:
                    raise ValidationError(
                        f"Failed to read updated record: {model} with ID {record_id}"
                    )
                found = changes(rows_by_id(existing), rows_by_id(records), types, [record_id])
                extra, note = describe(found if types else None)
                records = [{k: v for k, v in records[0].items() if k in essential_fields}]

                # Process dates in the minimal record
                record = await run_blocking(
                    connection, self._process_record_dates, records[0], model, connection
                )

                # Generate direct URL to the record in Odoo
                base_url = (
                    getattr(connection, "_base_url", None)
                    or (self.config.url if self.config else "")
                ).rstrip("/")
                record_url = f"{base_url}/web#id={record_id}&model={model}&view_type=form"

                return {
                    "success": success,
                    "record": record,
                    "url": record_url,
                    "message": f"Successfully updated {model} record with ID {record_id}.{note}",
                    **extra,
                }

        except ValidationError:
            raise
        except NotFoundError as e:
            raise ValidationError(str(e)) from e
        except AccessControlError as e:
            raise ValidationError(f"AccessError: {e}") from e
        except OdooConnectionError as e:
            raise odoo_error_as_validation(e, writes=True) from e
        except Exception as e:
            logger.error(f"Error in record_update tool: {e}")
            sanitized_msg = ErrorSanitizer.sanitize_message(str(e))
            raise ValidationError(f"Failed to update record: {sanitized_msg}") from e

    async def _handle_delete_record_tool(
        self,
        model: str,
        record_id: int,
        connection_selector: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Handle delete record tool request."""
        try:
            connection, access_controller, sub = await self._get_user_context(
                connection_selector, writes=True
            )
            with perf_logger.track_operation("tool_delete_record", model=model):
                # Check model access
                await validate_access(connection, access_controller, model, "unlink")

                # Ensure we're connected
                if not connection.is_authenticated:
                    raise ValidationError("Not authenticated with Odoo")

                # Check if record exists. search, not read: Odoo's read answers
                # for an id that is not there, and unlink then "deletes" it.
                found = await run_blocking(
                    connection,
                    connection.search,
                    model,
                    [["id", "=", record_id]],
                    context={"active_test": False},
                )
                if not found:
                    raise NotFoundError(f"Record not found: {model} with ID {record_id}")
                existing = await run_blocking(connection, connection.read, model, [record_id])

                # Store some info about the record before deletion. Odoo returns
                # `False` (not a missing key) for an empty char field, so a plain
                # .get("name", default) yields False for unnamed records (e.g. a
                # draft credit note). Fall through on any falsy value so
                # deleted_name stays a string.
                record = existing[0]
                record_name = record.get("name") or record.get("display_name") or f"ID {record_id}"

                # Delete the record
                success = await run_blocking(connection, connection.unlink, model, [record_id])

                return {
                    "success": success,
                    "deleted_id": record_id,
                    "deleted_name": record_name,
                    "message": f"Successfully deleted {model} record '{record_name}' (ID: {record_id})",
                }

        except ValidationError:
            raise
        except NotFoundError as e:
            raise ValidationError(str(e)) from e
        except AccessControlError as e:
            raise ValidationError(f"AccessError: {e}") from e
        except OdooConnectionError as e:
            raise odoo_error_as_validation(e, writes=True) from e
        except Exception as e:
            logger.error(f"Error in record_delete tool: {e}")
            sanitized_msg = ErrorSanitizer.sanitize_message(str(e))
            raise ValidationError(f"Failed to delete record: {sanitized_msg}") from e
