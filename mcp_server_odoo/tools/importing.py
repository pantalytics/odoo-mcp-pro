"""The record_import tool: Odoo's load() with external ids (upsert)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from mcp.types import ToolAnnotations

from ..access_control import AccessControlError
from ..error_handling import ValidationError
from ..error_sanitizer import ErrorSanitizer
from ..logging_config import perf_logger
from ..odoo_connection import OdooConnectionError
from ..schemas import ImportResult
from ._common import (
    MAX_BULK_SIZE,
    _current_sub,
    logger,
    odoo_error_as_validation,
    run_blocking,
    validate_access,
)
from .import_ids import imported_sentence, known_ids, refuse_repeated_ids
from .write_values import count_context


class ImportToolsMixin:
    """record_import tool."""

    def _register_import_tools(self):
        """Register record_import with the MCP server (after the bulk tools)."""

        @self.tool(
            title="Import Records (Upsert with External IDs)",
            annotations=ToolAnnotations(
                read_only_hint=False,
                destructive_hint=True,  # overwrites stored values
                idempotent_hint=True,
                open_world_hint=True,
            ),
        )
        async def record_import(
            model: str,
            fields: List[str],
            data: List[List[str]],
            context: Optional[Dict[str, Any]] = None,
            connection: Optional[str] = None,
        ) -> ImportResult:
            """Import records with Odoo's load(), the same as its CSV import.

            Rows with an external id are updated, not duplicated, so running
            an import twice gives the same result.

            Args:
                fields: Column names. 'id' is the external id column (e.g.
                    '__import__.partner_acme'). 'parent_id/id' references a related
                    record by external id, 'parent_id/.id' by database id.
                data: Rows as lists of strings, e.g.
                    [["__import__.partner_acme", "Acme Corp", "True"]].
                context: Optional. Useful keys: tracking_disable (no mail or
                    activity notifications), allowed_company_ids ([id]),
                    defer_fields_computation, lang (e.g. 'nl_BE': write translatable
                    fields in that language; if en_US is not active, Odoo also
                    writes it as the base text other languages fall back to. Odoo's
                    update_field_translations method sets one translation only).
                connection: Optional id of the Odoo connection to act on (hosted only).

            Returns:
                Counts of created and updated records, and any errors.
            """
            result = await self._handle_import_records_tool(
                model, fields, data, context, connection
            )
            self._track_usage(_current_sub.get(), "record_import")
            return ImportResult(**result)

    async def _handle_import_records_tool(
        self,
        model: str,
        fields: List[str],
        data: List[List[str]],
        context: Optional[Dict[str, Any]] = None,
        connection_selector: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Handle record_import tool request using Odoo's load() method."""
        try:
            connection, access_controller, sub = await self._get_user_context(
                connection_selector, writes=True
            )
            with perf_logger.track_operation("tool_import_records", model=model):
                await validate_access(connection, access_controller, model, "create")
                await validate_access(connection, access_controller, model, "write")
                if not connection.is_authenticated:
                    raise ValidationError("Not authenticated with Odoo")
                if not fields:
                    raise ValidationError("fields cannot be empty")
                if not data:
                    raise ValidationError("data cannot be empty")
                if len(data) > MAX_BULK_SIZE:
                    raise ValidationError(
                        f"Import limited to {MAX_BULK_SIZE} rows, got {len(data)}"
                    )

                # Validate that all rows have the same number of columns as fields
                for i, row in enumerate(data):
                    if len(row) != len(fields):
                        raise ValidationError(
                            f"Row {i} has {len(row)} values but {len(fields)} fields were specified"
                        )

                # Validate context keys (prevent dangerous keys like 'su')
                safe_context = None
                if context:
                    allowed_keys = {
                        "tracking_disable",
                        "allowed_company_ids",
                        "defer_fields_computation",
                        "lang",
                        "tz",
                        "no_reset_password",
                    }
                    unsafe_keys = set(context.keys()) - allowed_keys
                    if unsafe_keys:
                        raise ValidationError(f"Context contains disallowed keys: {unsafe_keys}")
                    safe_context = context

                # Ensure all values are strings (Odoo load() expects strings)
                str_data = [[str(v) if v is not None else "" for v in row] for row in data]

                refuse_repeated_ids(fields, str_data)
                safe_context = count_context(model, fields, safe_context)
                known = await run_blocking(
                    connection, known_ids, connection, model, fields, str_data
                )
                if (safe_context or {}).get("inventory_mode"):
                    known = None  # a count lands on the line that is there, or a new one
                result = await run_blocking(
                    connection, connection.load_records, model, fields, str_data, safe_context
                )

                # Parse Odoo load() result
                ids = result.get("ids", []) or []
                messages = result.get("messages", []) or []

                # Filter out False/None from ids (failed rows return False)
                valid_ids = [id_ for id_ in ids if id_]

                # Odoo reports problems per row as messages. Warnings matter
                # too: "found multiple matches for X" links the first match.
                def _row_message(msg: Dict[str, Any]) -> Dict[str, Any]:
                    entry = {
                        "row": msg.get("rows", {}).get("from", -1),
                        "message": msg.get("message", ""),
                        "type": msg.get("type", "error"),
                    }
                    if msg.get("field"):
                        entry["field"] = msg["field"]
                    return entry

                errors = [_row_message(m) for m in messages if m.get("type") == "error"]
                warnings = [_row_message(m) for m in messages if m.get("type") == "warning"]

                success = len(errors) == 0

                # Build summary
                if success:
                    message = imported_sentence(model, len(valid_ids), fields, known)
                    if warnings:
                        message += f", with {len(warnings)} warning(s): check `warnings`"
                elif not valid_ids:
                    # load() rolls the whole batch back on any error
                    message = (
                        f"Nothing was imported: {len(errors)} error(s), and Odoo rolls "
                        f"back all {len(data)} row(s) when any row fails. Fix the "
                        f"rows in `errors` and send all rows again."
                    )
                else:
                    message = (
                        f"Import completed with {len(errors)} error(s). "
                        f"{len(valid_ids)} record(s) succeeded."
                    )

                return {
                    "success": success,
                    "imported": len(valid_ids),
                    "errors": errors,
                    "warnings": warnings,
                    "ids": valid_ids,
                    "model": model,
                    "message": message,
                }

        except ValidationError:
            raise
        except AccessControlError as e:
            raise ValidationError(f"AccessError: {e}") from e
        except OdooConnectionError as e:
            raise odoo_error_as_validation(e, writes=True) from e
        except Exception as e:
            logger.error(f"Error in record_import tool: {e}")
            sanitized_msg = ErrorSanitizer.sanitize_message(str(e))
            raise ValidationError(f"Import failed: {sanitized_msg}") from e
