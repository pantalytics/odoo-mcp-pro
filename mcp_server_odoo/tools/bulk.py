"""Bulk create/update/delete MCP tools."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from mcp.types import ToolAnnotations

from ..access_control import AccessControlError
from ..companies import bulk_company_context, write_company_context
from ..error_handling import ValidationError
from ..error_sanitizer import ErrorSanitizer
from ..logging_config import perf_logger
from ..odoo_connection import OdooConnectionError
from ..schemas import (
    BulkCreateResult,
    BulkDeleteResult,
    BulkUpdateResult,
)
from ._common import (
    MAX_BULK_SIZE,
    _current_sub,
    logger,
    odoo_error_as_validation,
    run_blocking,
    validate_access,
)
from .attachment_content import map_attachment_content
from .field_hints import refuse_ignored_values
from .not_saved import update_sentence
from .write_changes import changes_since, snapshot
from .write_values import (
    count_context,
    group_by_merged,
    lang_context,
    merge_properties,
    prepare_values,
)


def partly_written(model: str, written: List[int], ids: List[int], exc: Exception):
    """The error for a records_update that stopped after some groups were saved."""
    rest = [rid for rid in ids if rid not in written]
    return ValidationError(
        f"{model} record(s) {written} were updated, {rest} were not: "
        f"{ErrorSanitizer.sanitize_message(str(exc))}. Resend only {rest}."
    )


class BulkToolsMixin:
    """records_create, records_update and records_delete tools (record_import: importing.py)."""

    def _register_bulk_tools(self):
        """Register bulk operation tool handlers with the MCP server."""

        # --- Bulk Operations ---

        @self.tool(
            title="Create Records (Bulk)",
            annotations=ToolAnnotations(
                read_only_hint=False,
                destructive_hint=False,
                idempotent_hint=False,
                open_world_hint=True,
            ),
        )
        async def records_create(
            model: str,
            vals_list: List[Dict[str, Any]],
            lang: Optional[str] = None,
            connection: Optional[str] = None,
        ) -> BulkCreateResult:
            """Create many records in one call (max 1000).

            Much faster than creating the records one at a time.

            Args:
                vals_list: One dict of field values per record, e.g.
                    [{"name": "Alice"}, {"name": "Bob"}].
                lang: e.g. 'de_DE': write translatable fields in that language.
                connection: Optional id of the Odoo connection to act on (hosted only).

            Returns:
                Created ids and count.
            """
            result = await self._handle_create_records_tool(model, vals_list, connection, lang)
            self._track_usage(_current_sub.get(), "records_create")
            return BulkCreateResult(**result)

        @self.tool(
            title="Update Records (Bulk)",
            annotations=ToolAnnotations(
                read_only_hint=False,
                destructive_hint=True,  # overwrites stored values
                idempotent_hint=True,
                open_world_hint=True,
            ),
        )
        async def records_update(
            model: str,
            record_ids: List[int],
            values: Dict[str, Any],
            lang: Optional[str] = None,
            connection: Optional[str] = None,
        ) -> BulkUpdateResult:
            """Write the same values to many records at once (max 1000).

            For mass updates: tagging contacts, changing statuses.

            Args:
                values: A properties field takes only the keys to change, as
                    {"key": value}; other properties are kept.
                lang: e.g. 'de_DE': write translatable fields in that language.
                connection: Optional id of the Odoo connection to act on (hosted only).

            Returns:
                Updated ids and count, and `changes`: per record, each field whose
                value moved, old and new.
            """
            result = await self._handle_update_records_tool(
                model, record_ids, values, connection, lang
            )
            self._track_usage(_current_sub.get(), "records_update")
            return BulkUpdateResult(**result)

        @self.tool(
            title="Delete Records (Bulk)",
            annotations=ToolAnnotations(
                read_only_hint=False,
                destructive_hint=True,
                idempotent_hint=False,
                open_world_hint=False,
            ),
        )
        async def records_delete(
            model: str,
            record_ids: List[int],
            connection: Optional[str] = None,
        ) -> BulkDeleteResult:
            """Delete many records in one call (max 1000).

            Args:
                connection: Optional id of the Odoo connection to act on (hosted only).

            Returns:
                Deleted ids and count.
            """
            result = await self._handle_delete_records_tool(model, record_ids, connection)
            self._track_usage(_current_sub.get(), "records_delete")
            return BulkDeleteResult(**result)

        self._register_import_tools()

    # --- Bulk Operation Handlers ---

    async def _handle_create_records_tool(
        self,
        model: str,
        vals_list: List[Dict[str, Any]],
        connection_selector: Optional[str] = None,
        lang: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Handle bulk create tool request."""
        try:
            connection, access_controller, sub = await self._get_user_context(
                connection_selector, writes=True
            )
            with perf_logger.track_operation("tool_create_records", model=model):
                await validate_access(connection, access_controller, model, "create")
                if not connection.is_authenticated:
                    raise ValidationError("Not authenticated with Odoo")
                if not vals_list:
                    raise ValidationError("vals_list cannot be empty")
                if len(vals_list) > MAX_BULK_SIZE:
                    raise ValidationError(
                        f"Bulk create limited to {MAX_BULK_SIZE} records, got {len(vals_list)}"
                    )

                vals_list = await map_attachment_content(connection, model, vals_list)
                await refuse_ignored_values(connection, model, vals_list)
                vals_list = await prepare_values(connection, model, vals_list)
                context = lang_context(bulk_company_context(vals_list), lang)
                names = {name for values in vals_list for name in values}
                created_ids = await run_blocking(
                    connection,
                    connection.create_bulk,
                    model,
                    vals_list,
                    context=count_context(model, names, context),
                )

                return {
                    "success": True,
                    "created_ids": created_ids,
                    "count": len(created_ids),
                    "model": model,
                    "message": f"Successfully created {len(created_ids)} {model} record(s)",
                }

        except ValidationError:
            raise
        except AccessControlError as e:
            raise ValidationError(f"AccessError: {e}") from e
        except OdooConnectionError as e:
            raise odoo_error_as_validation(e, writes=True) from e
        except Exception as e:
            logger.error(f"Error in records_create tool: {e}")
            sanitized_msg = ErrorSanitizer.sanitize_message(str(e))
            raise ValidationError(f"Bulk create failed: {sanitized_msg}") from e

    async def _handle_update_records_tool(
        self,
        model: str,
        record_ids: List[int],
        values: Dict[str, Any],
        connection_selector: Optional[str] = None,
        lang: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Handle bulk update tool request."""
        try:
            connection, access_controller, sub = await self._get_user_context(
                connection_selector, writes=True
            )
            with perf_logger.track_operation("tool_update_records", model=model):
                await validate_access(connection, access_controller, model, "write")
                if not connection.is_authenticated:
                    raise ValidationError("Not authenticated with Odoo")
                if not record_ids:
                    raise ValidationError("record_ids cannot be empty")
                if not values:
                    raise ValidationError("values cannot be empty")
                if len(record_ids) > MAX_BULK_SIZE:
                    raise ValidationError(
                        f"Bulk update limited to {MAX_BULK_SIZE} records, got {len(record_ids)}"
                    )

                (values,) = await map_attachment_content(connection, model, [values])
                await refuse_ignored_values(connection, model, [values])
                values = (await prepare_values(connection, model, [values]))[0]
                context = await write_company_context(connection, model, record_ids, values)
                context = lang_context(context, lang)
                taken = await snapshot(connection, model, record_ids, values, context)
                # A partial properties value is merged per record (#255); the
                # records that end up with the same value are written together.
                merged = await merge_properties(connection, model, record_ids, values)
                groups = (
                    group_by_merged(model, record_ids, merged)
                    if merged is not None
                    else [record_ids]
                )
                written: List[int] = []
                for ids in groups:
                    vals = {**values, **(merged or {}).get(ids[0], {})}
                    try:
                        await run_blocking(
                            connection, connection.write, model, ids, vals, context=context
                        )
                    except Exception as e:
                        if not written:
                            raise
                        raise partly_written(model, written, record_ids, e) from e
                    written += ids
                extra, note = await changes_since(connection, model, record_ids, taken)
                saved, done = update_sentence(f"{len(record_ids)} {model} record(s)", values, extra)

                return {
                    "success": saved,
                    "updated_ids": record_ids,
                    "count": len(record_ids),
                    "model": model,
                    "message": done + note,
                    **extra,
                }

        except ValidationError:
            raise
        except AccessControlError as e:
            raise ValidationError(f"AccessError: {e}") from e
        except OdooConnectionError as e:
            raise odoo_error_as_validation(e, writes=True) from e
        except Exception as e:
            logger.error(f"Error in records_update tool: {e}")
            sanitized_msg = ErrorSanitizer.sanitize_message(str(e))
            raise ValidationError(f"Bulk update failed: {sanitized_msg}") from e

    async def _handle_delete_records_tool(
        self,
        model: str,
        record_ids: List[int],
        connection_selector: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Handle bulk delete tool request."""
        try:
            connection, access_controller, sub = await self._get_user_context(
                connection_selector, writes=True
            )
            with perf_logger.track_operation("tool_delete_records", model=model):
                await validate_access(connection, access_controller, model, "unlink")
                if not connection.is_authenticated:
                    raise ValidationError("Not authenticated with Odoo")
                if not record_ids:
                    raise ValidationError("record_ids cannot be empty")
                if len(record_ids) > MAX_BULK_SIZE:
                    raise ValidationError(
                        f"Bulk delete limited to {MAX_BULK_SIZE} records, got {len(record_ids)}"
                    )

                # Odoo's unlink skips ids that do not exist and still returns
                # true, so check first: "deleted 3" must mean three were there.
                # search, not read: read answers for an id that is not there.
                existing = await run_blocking(
                    connection,
                    connection.search,
                    model,
                    [["id", "in", record_ids]],
                    context={"active_test": False},
                )
                found = set(existing or [])
                missing = [id_ for id_ in record_ids if id_ not in found]
                if missing:
                    raise ValidationError(
                        f"No {model} record with id(s) {missing}: already deleted or "
                        f"never existed. Nothing was deleted; resend without them."
                    )

                await run_blocking(connection, connection.unlink, model, record_ids)

                return {
                    "success": True,
                    "deleted_ids": record_ids,
                    "count": len(record_ids),
                    "model": model,
                    "message": f"Successfully deleted {len(record_ids)} {model} record(s)",
                }

        except ValidationError:
            raise
        except AccessControlError as e:
            raise ValidationError(f"AccessError: {e}") from e
        except OdooConnectionError as e:
            raise odoo_error_as_validation(e, writes=True) from e
        except Exception as e:
            logger.error(f"Error in records_delete tool: {e}")
            sanitized_msg = ErrorSanitizer.sanitize_message(str(e))
            raise ValidationError(f"Bulk delete failed: {sanitized_msg}") from e
